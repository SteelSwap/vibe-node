"""The V2 LedgerDB on ``ExtLedgerState`` (m7.6.3b): real preview headers, forkers, rollbacks.

Evidence, all written by Haskell:

* Preview ``PraosState`` values a Haskell node wrote and the original headers
  between them (``tests/fixtures/praos/preview``, the m7.3.13b fixtures). The
  LedgerDB is opened on the state of slot 89765262, replays the blocks up to
  slot 89766608 as its ImmutableDB (``initReapplyBlock``) and takes the rest
  through ``validateFork`` with ``k = 100``. Its header state at slot 89766608
  (the anchor) and at slot 89771093 (the volatile tip, across the Conway epoch
  1038/1039 boundary) equals the ``PraosState`` the Haskell node wrote there.
  A second replay runs the 282 blocks of Conway epoch 1038 (both ends written
  by 11.2.4) through ``validateFork`` at preview's ``k = 432``.
* The telescope's past-era bounds come from a Haskell preview ledger snapshot
  (``tests/conformance/vectors/consensus/hfc-telescope``); the header state
  history's slot times are that snapshot's Conway start ``Bound`` plus one
  second per slot (preview ``shelley-genesis.json`` ``slotLength``).
* The rest is Haskell's LedgerDB semantics: ``openStateRefAtTarget``
  (V2.hs:635-665: ``PointTooOld``, ``PointNotOnChain``, ``ExceededRollback``),
  ``validate`` (Forker.hs:299-366, ``ValidateExceededRollBack`` for a rollback
  past the window, CDB-M2), ``forkerCurrentPoint`` and
  ``ledgerStateReadOnlyForker`` (Forker.hs:194-221, a read-only forker at a
  ``SpecificPoint`` inside the window, CDB-17), ``currentPoint`` and
  ``configLedgerDb`` (API.hs:360-364, 404-414), ``implGetHeaderStateHistory``
  (V2.hs:286-308) and the HFC ``CanUpgradeLedgerTables`` (HardFork/Combinator/
  Ledger.hs:1254-1265).

The blocks are headers only, so the era ledger is the envelope-only fake
(:mod:`vibe.cardano.testing.fakes.era_ledger`; Conway's real ledger, M7.4.25,
needs block bodies), and only the header state and the tip follow the chain; the ``NewEpochState`` and
the tables stay as they were. The ledger view therefore comes from the golden
``LedgerState_Conway`` (its pool distribution and parameters are not
preview's): the preview blocks are reapplied as Haskell does a block it
applied before (``ReapplyVal``, the previously-applied set), and a block applied
for the first time is fully validated and rejected by the golden parameters.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.block.real_point import block_real_point
from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.byron.ledger import ByronLedgerState
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, UnsupportedEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader, OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkState,
    decode_telescope_from,
)
from vibe.cardano.consensus.header_validation import AnnTip, HeaderState, HeaderStateHistory
from vibe.cardano.consensus.ledger.extended import (
    ComputeLedgerEvents,
    ExtLedgerCfg,
    ExtLedgerState,
    ExtValidationError,
    ExtValidationErrorHeader,
    TopLevelConfig,
)
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley.block import mk_shelley_header
from vibe.cardano.consensus.shelley.ledger import ShelleyTip
from vibe.cardano.core_types import TxId, TxIn
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.storage.ledger_db import ext_ledger as xl
from vibe.cardano.storage.ledger_db.api import (
    Delete,
    ExceededRollback,
    ImmutableTip,
    Insert,
    LedgerDbCfg,
    NoPreviousQuery,
    PointNotOnChain,
    PointTooOld,
    SpecificPoint,
    ValidateExceededRollBack,
    ValidateLedgerError,
    ValidateSuccessful,
    VolatileTip,
    config_ledger_db,
    current_point,
    forker_current_point,
    ledger_state_read_only_forker,
    open_read_only_forker,
)
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger
from vibe.cardano.testing.ledger_db_v2 import OpenedLedgerDB, open_ledger_db

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
PREVIEW = ROOT / "packages/vibe-cardano/tests/fixtures/praos/preview"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
PREVIEW_BOUNDS = (
    ROOT / "tests/conformance/vectors/consensus/hfc-telescope/preview-past-bounds.json"
)
EVS = ComputeLedgerEvents.OmitLedgerEvents
CONWAY = CardanoEra.CONWAY
PREVIEW_K = 432
"""Preview's security parameter (``securityParam`` in the preview Shelley genesis)."""


def _read(path: Path) -> bytes:
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell evidence {path}: check out submodules")
        pytest.skip(f"{path.name} not checked out (git submodule update)")
    return path.read_bytes()


# ---------------------------------------------------------------------------
# The preview setup of the m7.3.13b test (tests/consensus/test_ext_ledger_tick_apply.py)
# ---------------------------------------------------------------------------

PREVIEW_ASC = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))


def _praos_params(era: CardanoEra) -> P.PraosParams:
    return P.mk_praos_params(
        era,
        slots_per_kes_period=129600,
        active_slots_coeff=PREVIEW_ASC,
        security_param=PREVIEW_K,
        max_kes_evolutions=62,
        max_major_pv=MaxMajorProtVer(11),
    )


def _top_level_config() -> TopLevelConfig:
    _read(PREVIEW_CONFIG)
    npc = build_node_configuration(["run", "--config", str(PREVIEW_CONFIG)])
    ledger = cardano_ledger_config(read_cardano_protocol_params(npc.protocol_config))
    per_era: list[Any] = [object()] * 8
    per_era[CardanoEra.BABBAGE] = _praos_params(CardanoEra.BABBAGE)
    per_era[CardanoEra.CONWAY] = _praos_params(CardanoEra.CONWAY)
    protocol = hfp.HardForkConsensusConfig(PREVIEW_K, ledger.shape, tuple(per_era))
    return TopLevelConfig(
        protocol=protocol, ledger=ledger, block=None, codec=None, storage=None, checkpoints={}
    )


def _preview_past() -> tuple[tuple[Any, ...], Any]:
    vec = json.loads(PREVIEW_BOUNDS.read_bytes())
    raw = bytes.fromhex("87" + "".join(vec["past"]) + "82" + vec["current_start"] + "00")
    st = decode_telescope_from(VersionedDecoder(raw, 2), lambda d, _era: d.decode_word8())
    return st.past, st.current.current_start


def _praos_bytes(name: str) -> bytes:
    """A preview ``PraosState``; a 10.x 7-field state gets a neutral previous epoch
    nonce (ouroboros-consensus 5598d9fbbb added the field; the first epoch
    boundary overwrites it), as the m7.3.13b test reads it.
    """
    data = (PREVIEW / name).read_bytes()
    if data[2] == 0x87:
        r = CborReader(data)
        r.decode_list_len(), r.decode_word(), r.decode_list_len()
        for _ in range(5):
            r.skip_term()
        at = r.offset()
        data = bytes([0x82, 0x00, 0x88]) + data[3:at] + NEUTRAL_NONCE.to_cbor() + data[at:]
    return data


class _Block:
    """A Cardano block with an empty body, as far as the LedgerDB and ``tick_then_*`` read it.

    ``needed_tx_ins_for_block`` is ``neededTxInsForBlock`` of a block without
    transactions: the empty set (cardano-ledger Block.hs:99-109).
    """

    def __init__(self, era: CardanoEra, header: Any) -> None:
        self.era_index = int(era)
        self._header = HardForkHeader(int(era), header)

    def get_header(self) -> HardForkHeader:
        return self._header

    def get_header_fields(self) -> Any:
        return self._header.get_header_fields()

    def needed_tx_ins_for_block(self) -> frozenset[Any]:
        return frozenset()


def _blocks(name: str) -> list[_Block]:
    data = (PREVIEW / name).read_bytes()
    r = VersionedDecoder(data, 9)
    out = []
    while not r.at_end():
        out.append(_Block(CONWAY, mk_shelley_header(decode_header(r))))
    return out


def _slot(b: _Block) -> int:
    return b.get_header_fields().slot  # type: ignore[no-any-return]


def _ext_state(praos: bytes, first: _Block, start_slot: int) -> ExtLedgerState[Any]:
    """Preview's telescope (Haskell bounds) around the golden Conway ledger state, its
    tip moved to ``start_slot``; the header state holds ``praos``.
    """
    past, conway_start = _preview_past()
    golden = sd.decode_disk_ledger_state(_read(DISK / "LedgerState_Conway"))
    fields = first.get_header_fields()
    prev = first.get_header().header_prev_hash().hash
    shelley = replace(
        golden.current.current_state,
        shelley_ledger_tip=ShelleyTip(start_slot, fields.block_no - 1, prev),
        shelley_ledger_tables=None,
    )
    ledger = HardForkState(past, Current(conway_start, shelley))
    chain_dep = HardForkState(past, Current(conway_start, P.decode_praos_state(praos)))
    tip = AnnTip(start_slot, fields.block_no - 1, OneEraTipInfo(int(CONWAY), prev))
    return ExtLedgerState(ledger, HeaderState(tip, chain_dep))


def _praos_of(st: ExtLedgerState[Any]) -> bytes:
    return P.encode_praos_state(st.header_state.header_state_chain_dep.current.current_state)


def _point(b: _Block) -> Point:
    f = b.get_header_fields()
    return Point(f.slot, f.hash)


def _ops() -> xl.ExtLedgerApplyBlock:
    return xl.ExtLedgerApplyBlock(ExtLedgerCfg(_top_level_config()))


def _open(
    k: int, genesis: ExtLedgerState[Any], immutable: list[_Block], ops: Any = None
) -> OpenedLedgerDB:
    return open_ledger_db(
        k,
        immutable,
        ops=ops if ops is not None else _ops(),
        genesis_fn=lambda: (genesis, {}),
        backend_args=InMemoryArgs(upgrade=xl.upgrade_tables),
    )


def _seed_prev_applied(db: OpenedLedgerDB, blocks: list[_Block]) -> None:
    """These preview blocks were applied before (ChainSel validated them once): they
    are reapplied, as ``validate`` does for points in ``prevApplied`` (Forker.hs:311-327).
    """
    db.ldb._add_prev_applied(db.ldb.env, [block_real_point(b) for b in blocks])


def _window(db: OpenedLedgerDB) -> Any:
    """The volatile ``LedgerSeq`` (``getVolatileLedgerSeq``, V2.hs:594-599)."""
    return db.ldb._volatile(db.ldb.env)


def _validate(db: OpenedLedgerDB, n: int, blocks: list[_Block], chunk: int = 50) -> None:
    for i in range(0, len(blocks), chunk):
        res = db.validate(n if i == 0 else 0, blocks[i : i + chunk])
        assert isinstance(res, ValidateSuccessful), res


@pytest.fixture(scope="module")
def epoch_boundary() -> dict[str, Any]:
    """The 89765262 → 89771093 replay: 41 immutable blocks, 148 through ``validateFork``."""
    blocks = [b for b in _blocks("headers_89765263_89771093.cbor") if 89765262 < _slot(b)]
    cut = next(i for i, b in enumerate(blocks) if _slot(b) == 89766608) + 1
    genesis = _ext_state(_praos_bytes("praos_state_89765262.cbor"), blocks[0], 89765262)
    with hfl.with_era_ledgers({CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        db = _open(100, genesis, blocks[:cut])
        after_replay = db.ldb.get_volatile_tip()
        immutable_after_replay = db.ldb.get_immutable_tip()
        _seed_prev_applied(db, blocks[cut:])
        _validate(db, 0, blocks[cut:])
    return {
        "db": db,
        "blocks": blocks,
        "cut": cut,
        "after_replay": after_replay,
        "immutable_after_replay": immutable_after_replay,
    }


# ---------------------------------------------------------------------------
# Haskell's PraosState at the Haskell-written points
# ---------------------------------------------------------------------------


def test_replay_ends_in_the_haskell_state_of_slot_89766608(epoch_boundary: Any) -> None:
    """The ImmutableDB replay (``initReapplyBlock``: ``reapplyThenPush``, which keeps one
    state, LedgerSeq.hs:235-262) ends in the ``PraosState`` the Haskell node wrote at
    slot 89766608, as both the volatile and the immutable tip.
    """
    st = epoch_boundary["after_replay"]
    assert epoch_boundary["immutable_after_replay"] is st
    assert _praos_of(st) == _praos_bytes("praos_state_89766608.cbor")
    last = epoch_boundary["blocks"][epoch_boundary["cut"] - 1].get_header_fields()
    assert xl.ext_get_tip(st) == Point(89766608, last.hash)


def test_volatile_tip_is_the_haskell_state_of_slot_89771093(epoch_boundary: Any) -> None:
    """``validateFork`` over the remaining 148 blocks, across the epoch 1038/1039
    boundary, ends in the ``PraosState`` an 11.2.4 node wrote at slot 89771093.
    """
    db, blocks = epoch_boundary["db"], epoch_boundary["blocks"]
    tip = db.ldb.get_volatile_tip()
    assert _praos_of(tip) == (PREVIEW / "praos_state_89771093.cbor").read_bytes()
    last = blocks[-1].get_header_fields()
    assert tip.header_state.header_state_tip == AnnTip(
        last.slot, last.block_no, OneEraTipInfo(int(CONWAY), last.hash)
    )
    assert current_point(db.ldb) == _point(blocks[-1])
    # The window holds k states: the anchor is the 100th newest block's predecessor.
    assert _window(db).max_rollback() == 100
    assert xl.ext_get_tip(db.ldb.get_immutable_tip()) == _point(blocks[-101])


def test_epoch_1038_replay_through_validate_fork_at_preview_k() -> None:
    """The 282 blocks of Conway epoch 1038 (states written by 11.2.4 at both ends)
    through ``validateFork`` at ``k = 432``: the tip is Haskell's slot-89743744 state.
    """
    blocks = [
        b for b in _blocks("headers_89735035_89743744.cbor") if 89735034 < _slot(b) <= 89743744
    ]
    genesis = _ext_state((PREVIEW / "praos_state_89735034.cbor").read_bytes(), blocks[0], 89735034)
    with hfl.with_era_ledgers({CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        db = _open(PREVIEW_K, genesis, [])
        _seed_prev_applied(db, blocks)
        _validate(db, 0, blocks, chunk=100)
    assert (
        _praos_of(db.ldb.get_volatile_tip())
        == (PREVIEW / "praos_state_89743744.cbor").read_bytes()
    )
    assert db.ldb.get_immutable_tip() == genesis  # fewer than k blocks: nothing is immutable
    assert db.internals.get_num_ledger_tables_handles() == 1 + len(blocks)


# ---------------------------------------------------------------------------
# Forkers at every point of the window (CDB-17)
# ---------------------------------------------------------------------------


def test_a_read_only_forker_at_every_point_of_the_window(epoch_boundary: Any) -> None:
    """A ``SpecificPoint`` inside the window opens a forker on that point's state
    (``openStateRefAtTarget``, V2.hs:648-660); its ``LedgerState`` projection
    (``ledgerStateReadOnlyForker``, Forker.hs:204-221) is that state's ledger state.
    """
    db, blocks = epoch_boundary["db"], epoch_boundary["blocks"]
    window = [db.ldb.get_immutable_tip()] + [r.state for r in _window(db).refs]
    assert len(window) == 101
    for st in window:
        pt = xl.ext_get_tip(st)
        frk = db.ldb.open_forker_at_target(SpecificPoint(pt))
        assert not isinstance(frk, (PointTooOld, PointNotOnChain)), pt
        try:
            assert frk.forker_get_ledger_state() == st
            assert forker_current_point(frk) == pt
        finally:
            frk.forker_close()
        ro = open_read_only_forker(db.ldb, SpecificPoint(pt))
        assert not isinstance(ro, (PointTooOld, PointNotOnChain))
        lro = ledger_state_read_only_forker(ro)
        try:
            assert lro.roforker_get_ledger_state() == st.ledger_state
            assert lro.roforker_read_tables([]) == {}
            assert lro.roforker_range_read_tables(NoPreviousQuery()) == ({}, None)
            assert lro.roforker_read_statistics().ledger_table_size == 0
        finally:
            lro.roforker_close()
        assert db.ldb.get_past_ledger_state(pt) == st
    assert blocks  # the window ends at the tip
    assert xl.ext_get_tip(window[-1]) == _point(blocks[-1])


def test_targets_outside_the_window(epoch_boundary: Any) -> None:
    """A point older than the anchor is ``PointTooOld Nothing``; a point in the window's
    slot range but not on the chain is ``PointNotOnChain`` (V2.hs:648-660).
    """
    db, blocks = epoch_boundary["db"], epoch_boundary["blocks"]
    old = _point(blocks[10])
    assert db.ldb.open_forker_at_target(SpecificPoint(old)) == PointTooOld(None)
    inside = _point(blocks[-5])
    other = Point(inside.slot, bytes(32))
    assert db.ldb.open_forker_at_target(SpecificPoint(other)) == PointNotOnChain()
    for target, want in (
        (VolatileTip(), db.ldb.get_volatile_tip()),
        (ImmutableTip(), db.ldb.get_immutable_tip()),
    ):
        frk = db.ldb.open_forker_at_target(target)
        try:
            assert frk.forker_get_ledger_state() == want
        finally:
            frk.forker_close()


# ---------------------------------------------------------------------------
# Rollbacks (CDB-M2)
# ---------------------------------------------------------------------------


def test_a_rollback_past_k_is_validate_exceeded_rollback(epoch_boundary: Any) -> None:
    """``validate`` with more rollbacks than the window holds: ``ValidateExceededRollBack``
    with the window's size and the request (Forker.hs:341-344; ``withForkerByRollback``
    gives ``PointTooOld (Just ExceededRollback)``, V2.hs:661-665). Nothing changes.
    """
    db, blocks = epoch_boundary["db"], epoch_boundary["blocks"]
    before = db.ldb.get_volatile_tip()
    res = db.validate(101, blocks[-100:])
    assert res == ValidateExceededRollBack(
        ExceededRollback(rollback_maximum=100, rollback_requested=101)
    )
    assert db.ldb.get_volatile_tip() == before


def test_a_rollback_of_k_reapplies_to_the_same_state() -> None:
    """``k`` rollbacks then the same ``k`` blocks again (a fork switch onto the same
    chain): every block is in the previously-applied set, so it is reapplied and the
    tip is Haskell's slot-89771093 state again.
    """
    blocks = [b for b in _blocks("headers_89765263_89771093.cbor") if 89765262 < _slot(b)]
    genesis = _ext_state(_praos_bytes("praos_state_89765262.cbor"), blocks[0], 89765262)
    k = 20
    with hfl.with_era_ledgers({CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        db = _open(k, genesis, blocks[:-k])
        _seed_prev_applied(db, blocks[-k:])
        _validate(db, 0, blocks[-k:])
        tip = db.ldb.get_volatile_tip()
        assert isinstance(db.validate(k, blocks[-k:]), ValidateSuccessful)
        assert db.ldb.get_volatile_tip() == tip
        assert isinstance(db.validate(k - 1, blocks[-k + 1 :]), ValidateSuccessful)
        assert db.validate(k + 1, blocks[-k:]) == ValidateExceededRollBack(
            ExceededRollback(rollback_maximum=k, rollback_requested=k + 1)
        )
    assert (
        _praos_of(db.ldb.get_volatile_tip())
        == (PREVIEW / "praos_state_89771093.cbor").read_bytes()
    )


def test_a_block_applied_for_the_first_time_is_fully_validated() -> None:
    """A block not in the previously-applied set goes through ``tickThenApply``
    (``ApplyVal``, Forker.hs:311-327, 424-458): here ``validateHeader`` rejects it,
    since the golden ledger state's ``maxBlockHeaderSize`` is 0 (the envelope check,
    HeaderValidation.hs), so ``validateFork`` is ``ValidateLedgerError`` annotated with
    the tip it was applied to and the block's point; the LedgerDB is unchanged and
    the block is not marked as applied.
    """
    blocks = [b for b in _blocks("headers_89765263_89771093.cbor") if 89765262 < _slot(b)]
    genesis = _ext_state(_praos_bytes("praos_state_89765262.cbor"), blocks[0], 89765262)
    with hfl.with_era_ledgers({CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        db = _open(100, genesis, blocks[:5])
        res = db.validate(0, blocks[5:7])
    assert isinstance(res, ValidateLedgerError), res
    err = res.error
    assert err.ann_ledger_base_ref == _point(blocks[4])
    assert err.ann_ledger_err_ref == block_real_point(blocks[5])
    assert isinstance(err.ann_ledger_err, ExtValidationErrorHeader)
    assert "HeaderSizeTooLarge" in repr(err.ann_ledger_err)
    assert current_point(db.ldb) == _point(blocks[4])
    assert db.ldb.get_prev_applied() == frozenset()


# ---------------------------------------------------------------------------
# getHeaderStateHistory
# ---------------------------------------------------------------------------


def test_header_state_history_is_the_window_with_slot_times(epoch_boundary: Any) -> None:
    """``implGetHeaderStateHistory`` (V2.hs:286-308): the volatile sequence's header
    states, anchor included, each with ``slotToWallclock`` of its tip under the
    current state's ``hardForkSummary``: the Haskell Conway start ``Bound`` plus
    one second per slot (preview ``slotLength`` 1).
    """
    db = epoch_boundary["db"]
    hist = db.ldb.get_header_state_history()
    assert isinstance(hist, HeaderStateHistory)
    lseq = _window(db)
    states = [lseq.anchor()] + [r.state for r in lseq.refs]
    got = [hist.anchor, *hist.states]
    assert [h.hswt_header_state for h in got] == [s.header_state for s in states]
    _, conway_start = _preview_past()
    for h in got:
        slot = h.hswt_header_state.header_state_tip.ann_tip_slot_no
        want = conway_start.bound_time.seconds + (slot - conway_start.bound_slot)
        assert h.hswt_slot_time == RelativeTime(Fraction(want))
    assert hist.current().hswt_header_state == db.ldb.get_volatile_tip().header_state


# ---------------------------------------------------------------------------
# The ApplyBlock dictionary's own branches
# ---------------------------------------------------------------------------


def _tx_in(i: int) -> TxIn:
    return TxIn(TxId(bytes([i]) * 32), i)


def _tx_out(coin: int) -> CompactTxOut:
    # ``TxOutCompact'``: tag 0, a 29-byte enterprise address, ada-only value.
    return CompactTxOut(bytes([0, 29, 0x60]) + bytes(28) + bytes([0, coin]))


class _TableLedger:
    """An era ledger around the envelope-only fake whose tick carries ``tick``
    as ticking diffs and whose block spends ``spend`` and adds ``add``.

    Shelley's ``applyHelper`` reads the ticked state's values and returns the new
    ones (Ledger.hs:661-698); the LedgerDB dictionary takes their difference.
    """

    def __init__(self, tick: dict[Any, Any], spend: set[Any], add: dict[Any, Any]) -> None:
        self.inner = EnvelopeOnlyEraLedger("Conway")
        self.tick, self.spend, self.add = tick, spend, add
        self.seen: list[dict[Any, Any]] = []

    def apply_chain_tick_ledger_result(self, evs: Any, cfg: Any, slot: int, st: Any) -> Any:
        assert st.shelley_ledger_tables is None  # ticked without tables (forgetLedgerTables)
        lr = self.inner.apply_chain_tick_ledger_result(evs, cfg, slot, st)
        ticked = replace(lr.lr_result, ticked_shelley_ledger_tables=self.tick or None)
        return replace(lr, lr_result=ticked)

    def apply_block_ledger_result_with_validation(self, *a: Any) -> Any:
        st = a[-1]
        vals = dict(xl.iter_values(st.ticked_shelley_ledger_tables))
        self.seen.append(vals)
        lr = self.inner.apply_block_ledger_result_with_validation(*a)
        after = {k: v for k, v in vals.items() if k not in self.spend} | self.add
        return replace(lr, lr_result=replace(lr.lr_result, shelley_ledger_tables=after))


def _one_block_state() -> tuple[_Block, ExtLedgerState[Any]]:
    blocks = [b for b in _blocks("headers_89765263_89771093.cbor") if 89765262 < _slot(b)]
    return blocks[0], _ext_state(_praos_bytes("praos_state_89765262.cbor"), blocks[0], 89765262)


class _SpendingBlock(_Block):
    def __init__(self, blk: _Block, keys: frozenset[Any]) -> None:
        self.era_index = blk.era_index
        self._header = blk.get_header()
        self._keys = keys

    def needed_tx_ins_for_block(self) -> frozenset[Any]:
        return self._keys


@pytest.mark.parametrize("reapply", [False, True])
def test_tick_then_apply_reads_the_values_and_diffs_the_result(reapply: bool) -> None:
    """``tickThenApplyLedgerResult``/``tickThenReapplyLedgerResult`` (Abstract.hs:202-242):
    tick without tables, ``applyDiffForKeys`` of the forker's values with the tick's
    diffs for the block's keys, apply, and ``prependDiffs`` the tick's diffs to the
    block's (``calculateDifference``, Utils.hs:129-240; Diff.hs:76-195). The returned
    state has no tables (``forgetLedgerTables``).
    """
    a, b, c, d = (_tx_in(i) for i in range(4))
    blk0, st = _one_block_state()
    blk = _SpendingBlock(blk0, frozenset({a, b, c}))
    values = {a: _tx_out(1), b: _tx_out(2)}  # what the forker read for the block's keys
    tick = {b: Delete(), c: Insert(_tx_out(3))}
    ledger = _TableLedger(tick=tick, spend={a}, add={d: _tx_out(4)})
    ops = _ops()
    with hfl.with_era_ledgers({CONWAY: ledger}):
        if not reapply:
            # ``applyHelper`` runs the ledger first, then ``validateHeader``, which the
            # golden parameters reject (``maxBlockHeaderSize`` 0): the ledger saw the values.
            with pytest.raises(ExtValidationErrorHeader):
                ops.tick_then_apply(EVS, blk, st, values)
            assert ledger.seen == [{a: _tx_out(1), c: _tx_out(3)}]
            return
        new, diffs = ops.tick_then_reapply(EVS, blk, st, values)
    # applyDiffForKeys: b deleted by the tick, c inserted by it (a block key).
    assert ledger.seen == [{a: _tx_out(1), c: _tx_out(3)}]
    # prependDiffs tick block: the tick's b and c, then the block's a (spent) and d.
    assert diffs == {b: Delete(), c: Insert(_tx_out(3)), a: Delete(), d: Insert(_tx_out(4))}
    assert new.ledger_state.current.current_state.shelley_ledger_tables is None
    assert xl.ext_get_tip(new) == _point(blk)


def test_the_dictionary_is_haskells_apply_block_for_ext_ledger_state() -> None:
    """``ApplyBlock ExtLedgerState blk`` (Extended.hs:371-405): its error type is
    ``ExtValidationError``; ``GetTip`` is the ledger state's (Extended.hs:164-165);
    ``getBlockKeySets`` is the HFC's per-era dispatch (Ledger.hs:286-296): Byron's
    is empty (Byron/Ledger/Ledger.hs:239-240), a Shelley-based block's is
    ``neededTxInsForBlock``.
    """
    ops = _ops()
    assert ops.ledger_error is ExtValidationError
    blk, st = _one_block_state()
    assert ops.get_tip(st) == Point(89765262, blk.get_header().header_prev_hash().hash)
    byron = _Block(CONWAY, blk.get_header().header)
    byron.era_index = int(CardanoEra.BYRON)
    assert ops.get_block_key_sets(byron) == frozenset()
    keys = frozenset({_tx_in(1)})
    assert ops.get_block_key_sets(_SpendingBlock(blk, keys)) == keys
    # A raw Conway block: the era's getBlockKeySets over the decoded body (m7.4.25).
    from vibe.cardano.consensus.shelley.ledger import CONWAY_LEDGER
    from vibe.cardano.serialization.cardano_block import decode_disk_block_bytes

    raw = decode_disk_block_bytes(_read(DISK / "Block_Conway"))
    assert ops.get_block_key_sets(raw) == CONWAY_LEDGER.get_block_key_sets(raw) != frozenset()


def test_ext_get_tip_of_a_state_at_origin() -> None:
    """``getTip`` of a Shelley-based ledger state without a tip is ``GenesisPoint``
    (``shelleyTipToPoint``, Shelley/Ledger/Ledger.hs:264-270).
    """
    _, st = _one_block_state()
    cur = st.ledger_state.current
    origin = replace(cur.current_state, shelley_ledger_tip=None)
    ledger = HardForkState(st.ledger_state.past, replace(cur, current_state=origin))
    assert xl.ext_get_tip(replace(st, ledger_state=ledger)) is ORIGIN


def test_hard_fork_get_tip_of_a_byron_state() -> None:
    """A Byron tip era: ``getByronTip`` (``GenesisPoint`` on ``Left genesisHash``, else
    ``cvsLastSlot`` and ``cvsPreviousHash``), through the HFC ``getTip``
    (HardFork/Combinator/State.hs:62-81); anything else is not a ledger state.
    """
    _, st = _one_block_state()
    start = st.ledger_state.current.current_start
    assert xl.hard_fork_get_tip(HardForkState((), Current(start, ByronLedgerState()))) is ORIGIN
    byron = ByronLedgerState(byron_ledger_tip_block_no=3, cvs_last_slot=7, cvs_previous_hash=b"h")
    assert xl.hard_fork_get_tip(HardForkState((), Current(start, byron))) == Point(7, b"h")
    with pytest.raises(TypeError, match="not an era ledger state"):
        xl.hard_fork_get_tip(HardForkState((), Current(start, object())))


def test_era_ledger_results_without_tables_and_ticks_with_values_are_refused() -> None:
    """A Shelley-based ``applyHelper`` always returns its tables and a tick's are a
    ``DiffMK``: anything else is an era-ledger bug, refused rather than read as
    "every input spent" or as values.
    """
    a = _tx_in(1)
    blk0, st = _one_block_state()
    blk = _SpendingBlock(blk0, frozenset({a}))

    class _NoTables(_TableLedger):
        def apply_block_ledger_result_with_validation(self, *args: Any) -> Any:
            lr = super().apply_block_ledger_result_with_validation(*args)
            return replace(lr, lr_result=replace(lr.lr_result, shelley_ledger_tables=None))

    with hfl.with_era_ledgers({CONWAY: _NoTables(tick={}, spend=set(), add={})}):
        with pytest.raises(TypeError, match="carries no tables"):
            _ops().tick_then_reapply(EVS, blk, st, {a: _tx_out(1)})

    class _ValuesTick(_TableLedger):
        def apply_chain_tick_ledger_result(self, *args: Any) -> Any:
            lr = super().apply_chain_tick_ledger_result(*args)
            bad = replace(lr.lr_result, ticked_shelley_ledger_tables=xl_tables())
            return replace(lr, lr_result=bad)

    def xl_tables() -> Any:
        from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables

        return InMemoryUTxOTables({})

    with hfl.with_era_ledgers({CONWAY: _ValuesTick(tick={}, spend=set(), add={})}):
        with pytest.raises(TypeError, match="are a diff"):
            _ops().tick_then_reapply(EVS, blk, st, {})


# ---------------------------------------------------------------------------
# configLedgerDb, currentPoint
# ---------------------------------------------------------------------------


def test_config_ledger_db_is_haskells() -> None:
    """``configLedgerDb config evs`` (API.hs:404-414): ``configSecurityParam``
    (``hardForkConsensusConfigK``, HardFork/Combinator/Protocol.hs:133), the
    ``ExtLedgerCfg config`` (here the dictionary closing over it) and ``evs``.
    """
    cfg = _top_level_config()
    got = config_ledger_db(cfg, EVS)
    assert isinstance(got, LedgerDbCfg)
    assert got.ledger_db_cfg_sec_param == PREVIEW_K
    assert got.ledger_db_cfg_compute_ledger_events is EVS
    assert isinstance(got.ledger_db_cfg, xl.ExtLedgerApplyBlock)
    assert got.ledger_db_cfg.ext_ledger_cfg == ExtLedgerCfg(cfg)


def test_current_point_of_a_fresh_ledger_db() -> None:
    """``currentPoint`` is ``getTip`` of the volatile tip (API.hs:360-364)."""
    blk, st = _one_block_state()
    db = _open(10, st, [])
    assert current_point(db.ldb) == Point(89765262, blk.get_header().header_prev_hash().hash)
    assert current_point(db.ldb, get_tip=lambda s: ORIGIN) is ORIGIN


# ---------------------------------------------------------------------------
# CanUpgradeLedgerTables (HFC)
# ---------------------------------------------------------------------------


def _at_era(st: ExtLedgerState[Any], n_past: int) -> ExtLedgerState[Any]:
    """``st`` with its telescope cut to ``n_past`` past eras (the era index)."""
    ls = st.ledger_state
    return replace(st, ledger_state=HardForkState(ls.past[:n_past], ls.current))


def test_upgrade_tables_only_at_an_era_change() -> None:
    """``upgradeTables`` of the HFC (Ledger.hs:1254-1265): the tables are returned as
    they are (``orig``) when both telescopes are in the same era, and every value is
    ejected into and injected at the newer state's era (``extendTables``) when they
    differ; a Cardano ``TxOut``'s era steps are ``upgradeTxOut``, which keeps the
    compact constructor and its MemPack bytes (Allegra/Mary/Alonzo/Babbage/Conway
    ``TxOut.hs``), so the value is unchanged.
    """
    _, st = _one_block_state()
    assert xl.upgrade_tables(st, st) is None
    v = _tx_out(9)
    for era in (CardanoEra.SHELLEY, CardanoEra.BABBAGE):  # one step and five
        f = xl.upgrade_tables(_at_era(st, int(era)), st)
        assert f is not None
        assert f(v) == v
    # The bare hard fork ledger state names its era the same way.
    assert xl.upgrade_tables(st.ledger_state, st) is None


def test_indexed_unpack_outside_the_repair_eras() -> None:
    """Dijkstra's ``TxOut`` is outside the repair scope: ``UnsupportedEra``."""
    _, st = _one_block_state()
    ls = st.ledger_state
    dijkstra = HardForkState((*ls.past, ls.past[-1]), ls.current)
    with pytest.raises(UnsupportedEra):
        xl.indexed_unpack_tx_out(dijkstra, _tx_out(1).mempack())
    assert xl.indexed_unpack_tx_out(st, _tx_out(1).mempack()) == _tx_out(1)


def test_in_memory_duplicate_with_diffs_upgrades_before_the_diffs() -> None:
    """``implDuplicateWithDiffs`` (InMemory.hs:131-152): ``upgradeTables st0 diffs`` on
    the whole table, then ``applyDiff``. An upgrade that maps every value is seen by
    every key of the child, the diffs win over it, and the parent is unchanged.
    """
    from vibe.cardano.storage.ledger_db.v2.in_memory import new_in_memory_ledger_tables_handle

    calls: list[tuple[Any, Any]] = []

    def upgrade(st0: Any, st1: Any) -> Any:
        calls.append((st0, st1))
        return None if st0 == st1 else (lambda v: v + 100)

    res = InMemoryArgs(upgrade=upgrade).mk_resources(lambda _e: None, None)
    h0 = new_in_memory_ledger_tables_handle(res, {1: 1, 2: 2, 3: 3})
    same = h0.duplicate_with_diffs("e", "e", {2: Delete()})
    assert same.read("e", [1, 2, 3]) == {1: 1, 3: 3}
    up = h0.duplicate_with_diffs("e", "e1", {3: Insert(7), 4: Insert(8)})
    assert up.read("e1", [1, 2, 3, 4]) == {1: 101, 2: 102, 3: 7, 4: 8}
    assert up.tables_size == 4
    assert dict(up.read_all("e1")) == {1: 101, 2: 102, 3: 7, 4: 8}
    assert h0.read("e", [1, 2, 3]) == {1: 1, 2: 2, 3: 3}
    assert calls == [("e", "e"), ("e", "e1")]
