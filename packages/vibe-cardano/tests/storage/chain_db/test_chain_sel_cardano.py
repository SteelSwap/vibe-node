"""vibe's ChainSel with the Cardano ChainSel config, on Haskell-written preview headers (m7.6.6b).

The ported ChainSel (:mod:`vibe.cardano.storage.chain_db.chain_sel`, 6.6a)
runs with :func:`~vibe.cardano.consensus.hardfork.cardano.chain_sel.cardano_chain_sel_config`
over a real VolatileDB (in-memory file system) and the 6.3b V2 LedgerDB on
``ExtLedgerState``, as in ``tests/storage/ledger_db_v2/test_ext_ledger_state.py``:

* preview ``PraosState`` values a Haskell node wrote and the original headers
  between them (``tests/fixtures/praos/preview``): the LedgerDB opens on the
  state of slot 89765262 and replays the blocks up to slot 89766608 as its
  immutable chain; ChainSel adds the rest, across the Conway epoch 1038/1039
  boundary, ``k = 100``;
* the telescope's past-era bounds from a Haskell preview ledger snapshot
  (``tests/conformance/vectors/consensus/hfc-telescope``), so
  ``mkHeaderWithTime`` and ``slotToEpoch'`` run over Haskell's summary;
* the era ledger is the test fake ``EnvelopeOnlyEraLedger`` (M7.4.25's rename
  of the reapply-only placeholder) and the
  ledger view comes from the golden ``LedgerState_Conway``, whose
  ``maxBlockHeaderSize`` is 0: the preview blocks are seeded as previously
  applied (Haskell applied them), so ChainSel's ``validateFork`` reapplies
  them; a block applied for the first time is fully validated.

What is checked, all against Haskell's code at the cited lines
(ouroboros-consensus 5.5.0.0, ``CS`` = Storage/ChainDB/Impl/ChainSel.hs):

1. Adoption: every block extends the chain (``AddedToCurrentChain``,
   CS:968-981) and the tip's ``PraosState`` is the one an 11.2.4 node wrote
   at slot 89771093, byte for byte; ``SelectionChangedInfo`` carries
   ``slotToEpoch'`` of the tip over Haskell's summary (CS:1009-1022).
2. CDB-02: a header claiming ``blockNo = tip + 1000`` is a longer candidate,
   so it is tried, pipelined (``isPipelineable``, CS:1381-1394; the Shelley
   criterion, Shelley/Node/DiffusionPipelining.hs:95-111) and rejected by
   ``validateEnvelope``'s first check, ``UnexpectedBlockNo`` (HeaderValidation.hs:368-397),
   which becomes a trap (CS:1216-1226); the punishment is ``BlockItself``
   (CS:1331-1340); a re-add is ``IgnoreBlockAlreadyInVolatileDB``, since the
   block was stored before it was validated and ``isMember`` is checked
   before ``cdbInvalid`` (CS:435-447); and the real next header is adopted
   without being pipelined (its block number is below the trap's).
3. CDB-M1 / STOR-IV-M1: a sibling of the tip that wins the Praos tiebreak
   (``HigherOCert``, or the Conway restricted VRF rule) is switched to
   (``SwitchedToAFork``); after closing and reopening the VolatileDB and the
   LedgerDB, ``initialChainSelection`` (CS:115-266) picks the tip by the select
   view of the stored headers. Six slots apart the restricted VRF tiebreaker
   does not switch, but ``initialChainSelection`` sorts its candidates by the
   *unrestricted* ``Ord`` (``sortCandidates``, CS:1146-1148, over
   ``compareAnchoredFragments``, Util/AnchoredFragment.hs:114-142), so
   Haskell picks the lower VRF after a restart; vibe does too.
4. CDB-11: re-adding a selected block is ``IgnoreBlockAlreadyInVolatileDB``
   with no ``validateFork`` (CS:435-437).

The ImmutableDB is a stand-in holding only its tip: ChainSel reads nothing
else of it (``getTipAnchor``, CS:158-163), and a real one would back-fill
89 million empty slots of index.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.block.real_point import RealPoint, block_real_point
from vibe.cardano.consensus.hardfork.cardano import chain_sel as cs
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader, OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.diffusion_pipelining import (
    OneEraTentativeHeaderState,
)
from vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel import (
    HardForkTiebreakerView,
    OneEraReasonForSwitch,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkState,
    decode_telescope_from,
)
from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderEnvelopeFailure,
    HeaderState,
    UnexpectedBlockNo,
)
from vibe.cardano.consensus.ledger.extended import (
    ExtLedgerCfg,
    ExtLedgerState,
    ExtValidationErrorHeader,
    TopLevelConfig,
)
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.abstract import SelectView, SelectViewTiebreak
from vibe.cardano.consensus.protocol.praos_common import (
    HigherOCert,
    MaxMajorProtVer,
    VRFTiebreak,
)
from vibe.cardano.consensus.shelley.block import ShelleyBlock, mk_shelley_header, p_header_hash
from vibe.cardano.consensus.shelley.diffusion_pipelining import (
    HotIdentity,
    ShelleyTentativeHeaderState,
)
from vibe.cardano.consensus.shelley.ledger import ShelleyTip
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.keys import VKey, hash_key
from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_from_block
from vibe.cardano.network.block import ChainHash
from vibe.cardano.network.blockfetch.consensus_interface import (
    initial_with_fingerprint,
)
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.protocol.praos.header import decode_header, mk_header
from vibe.cardano.storage.chain_db.api import Invalidity, no_punishment
from vibe.cardano.storage.chain_db.chain_sel import (
    add_block_async,
    chain_sel_sync,
    initial_chain_selection,
)
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockTraceEvent,
    AddBlockValidation,
    AddedToCurrentChain,
    IgnoreBlockAlreadyInVolatileDB,
    IgnoreInvalidBlock,
    InternalChain,
    InvalidBlock,
    PipeliningEvent,
    RisingEdge,
    SetTentativeHeader,
    SwitchedToAFork,
    TrapTentativeHeader,
    Var,
    get_chain_sel_message,
    processed_chain_sel_message,
)
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.storage.immutable_db.api import BlockComponent, Tip
from vibe.cardano.storage.ledger_db import ext_ledger as xl
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger
from vibe.cardano.testing.fakes.fs import SimHasFS

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
PREVIEW = ROOT / "packages/vibe-cardano/tests/fixtures/praos/preview"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
PREVIEW_BOUNDS = (
    ROOT / "tests/conformance/vectors/consensus/hfc-telescope/preview-past-bounds.json"
)
CONWAY = CardanoEra.CONWAY
K = 100
PREVIEW_K = 432
PREVIEW_EPOCH = 86400
"""Preview's epoch length (``epochLength`` in the preview Shelley genesis; 86 400-slot epochs from slot 0)."""
CONWAY_HEADER_VERSION = 9
"""The decoder version the Conway headers of the fixtures are read at (as the 6.3b test does)."""


@pytest.fixture(autouse=True)
def _envelope_only_conway() -> Iterator[None]:
    """The Conway era ledger is the envelope-only test fake (M7.4.25's rename of the placeholder)."""
    with hfl.with_era_ledgers({CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        yield


def _read(path: Path) -> bytes:
    if not path.is_file():
        pytest.skip(f"{path.name} not checked out (git submodule update)")
    return path.read_bytes()


# ---------------------------------------------------------------------------
# The preview setup of the 6.3b test (test_ext_ledger_state.py)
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
    protocol = hfp.HardForkConsensusConfig(K, ledger.shape, tuple(per_era))
    return TopLevelConfig(
        protocol=protocol, ledger=ledger, block=None, codec=None, storage=None, checkpoints={}
    )


def _preview_past() -> tuple[tuple[Any, ...], Any]:
    vec = json.loads(PREVIEW_BOUNDS.read_bytes())
    raw = bytes.fromhex("87" + "".join(vec["past"]) + "82" + vec["current_start"] + "00")
    st = decode_telescope_from(VersionedDecoder(raw, 2), lambda d, _era: d.decode_word8())
    return st.past, st.current.current_start


def _praos_bytes(name: str) -> bytes:
    """A preview ``PraosState``; a 10.x 7-field state gets a neutral previous epoch nonce
    (the first epoch boundary overwrites it), as the 6.3b test reads it.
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


class _HeaderOnly:
    """The ``SL.Block`` of a block whose body ChainSel never reads: its header only."""

    __slots__ = ("block_header",)

    def __init__(self, header: Any) -> None:
        self.block_header = header


class _Block:
    """A Conway block with an empty body, as ChainSel, the VolatileDB and the LedgerDB read it.

    ``block`` is the ``ShelleyBlock`` the Cardano ``getHeader`` reads
    (``HardForkHeader . getHeader``); ``needed_tx_ins_for_block`` is that of a
    block without transactions (cardano-ledger Block.hs:99-109).
    """

    def __init__(self, era: CardanoEra, raw: Any) -> None:
        self.era_index = int(era)
        self.raw = raw
        self.block = ShelleyBlock(_HeaderOnly(raw), p_header_hash(raw))
        self._header = HardForkHeader(int(era), mk_shelley_header(raw))

    def get_header(self) -> HardForkHeader:
        return self._header

    def get_header_fields(self) -> Any:
        return self._header.get_header_fields()

    def needed_tx_ins_for_block(self) -> frozenset[Any]:
        return frozenset()


def _blocks(name: str) -> list[_Block]:
    data = (PREVIEW / name).read_bytes()
    r = VersionedDecoder(data, CONWAY_HEADER_VERSION)
    out = []
    while not r.at_end():
        out.append(_Block(CONWAY, decode_header(r)))
    return out


def _slot(b: _Block) -> int:
    return b.get_header_fields().slot  # type: ignore[no-any-return]


def _ext_state(praos: bytes, first: _Block, start_slot: int) -> ExtLedgerState[Any]:
    """Preview's telescope (Haskell bounds) around the golden Conway ledger state, its tip
    at ``start_slot``; the header state holds ``praos``.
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


_CACHE: dict[str, Any] = {}


def _preview() -> tuple[list[_Block], ExtLedgerState[Any], int]:
    """The 89765262 → 89771093 headers, the genesis state and the index after slot 89766608."""
    if "preview" not in _CACHE:
        blocks = [b for b in _blocks("headers_89765263_89771093.cbor") if 89765262 < _slot(b)]
        cut = next(i for i, b in enumerate(blocks) if _slot(b) == 89766608) + 1
        genesis = _ext_state(_praos_bytes("praos_state_89765262.cbor"), blocks[0], 89765262)
        _CACHE["preview"] = (blocks, genesis, cut)
    return _CACHE["preview"]  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------
# Header-only block codec of the VolatileDB: [era, header]
# ---------------------------------------------------------------------------


def _decode_header(era: int, raw: bytes) -> HardForkHeader:
    assert era == CONWAY, era
    return HardForkHeader(
        era, mk_shelley_header(decode_full(CONWAY_HEADER_VERSION, "Header", decode_header, raw))
    )


class _VolCodec:
    """``[era, header]`` with the header's original bytes, so the hash survives a reopen."""

    def encode_disk(self, blk: _Block) -> bytes:
        return bytes([0x82, blk.era_index]) + blk.raw.memo.original_bytes

    def decode_disk(self, raw: bytes) -> _Block:
        assert raw[0] == 0x82 and raw[1] < 24, raw[:2]
        return _Block(
            CardanoEra(raw[1]), _decode_header(raw[1], raw[2:]).header.shelley_header_raw
        )

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> HardForkHeader:
        return _decode_header(ctxt, raw_header)  # type: ignore[arg-type]

    def get_nested_ctxt(self, blk: _Block) -> object:
        return blk.era_index

    def get_binary_block_info(self, blk: _Block) -> tuple[int, int]:
        return 2, len(blk.raw.memo.original_bytes)

    def block_hash(self, blk: _Block) -> bytes:
        return blk.get_header_fields().hash  # type: ignore[no-any-return]

    def block_slot(self, blk: _Block) -> int:
        return blk.get_header_fields().slot  # type: ignore[no-any-return]

    def block_no(self, blk: _Block) -> int:
        return blk.get_header_fields().block_no  # type: ignore[no-any-return]

    def block_prev_hash(self, blk: _Block) -> ChainHash:
        return blk.get_header().header_prev_hash()

    def block_to_is_ebb(self, blk: _Block) -> bool:
        return False


class _ImmutableTip:
    """The ImmutableDB as ChainSel reads it: ``getTip`` (``getTipAnchor``, CS:158-163)."""

    def __init__(self, blk: _Block) -> None:
        f = blk.get_header_fields()
        self._tip = Tip(f.slot, False, f.block_no, f.hash)

    def get_tip(self) -> Tip:
        return self._tip


class Punish:
    """A punishment that records its invalidity."""

    def __init__(self) -> None:
        self.enacted: list[Invalidity] = []

    async def enact(self, invalidity: Invalidity) -> None:
        self.enacted.append(invalidity)


class CardanoChainDb:
    """ChainSel's ``ChainDbEnv`` over the Cardano config: VolatileDB, LedgerDB, cdbChain."""

    def __init__(self, immutable: list[_Block], genesis: ExtLedgerState[Any]) -> None:
        self.tlc = _top_level_config()
        self.cfg = cs.cardano_chain_sel_config(self.tlc)
        self.immutable = immutable
        self.genesis = genesis
        self.imm = _ImmutableTip(immutable[-1])
        self.vol_fs = SimHasFS()
        self.vol = self._open_vol()
        self.trace: list[Any] = []
        self.prev_applied: list[_Block] = []
        self.ldb = self._open_ledger_db()
        self.validate_calls = 0
        frag: AnchoredFragment[Any] = AnchoredFragment.empty(anchor_from_block(immutable[-1]))
        self.cdb: ChainDbEnv[Any, Any] = ChainDbEnv(
            immutable_db=self.imm,
            volatile_db=self.vol,
            ledger_db=self.ldb,
            unnest=lambda h: (h.era_index, b""),
            top_level_config=self.cfg,
            chain=InternalChain(frag, frag),
            tracer=self.trace.append,
            blocks_to_add_size=4,
        )

    def _open_vol(self) -> Any:
        return open_volatile_db(
            VolatileDbArgs(
                check_integrity=lambda _b: True,
                codec=_VolCodec(),
                has_fs=self.vol_fs,
                max_blocks_per_file=mk_blocks_per_file(8),
            )
        )

    def _open_ledger_db(self) -> Any:
        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=K,
            ledger_db_cfg=xl.ExtLedgerApplyBlock(ExtLedgerCfg(self.tlc)),
            ledger_db_cfg_compute_ledger_events=None,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=lambda: (self.genesis, {}),
            lgr_backend_args=InMemoryArgs(upgrade=xl.upgrade_tables),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)
        by_point = {block_real_point(b): b for b in self.immutable}

        def resolve(rp: RealPoint) -> Any:
            b = self.vol.get_block_component(BlockComponent.GET_BLOCK, rp.hash)
            return b if b is not None else by_point[rp]

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(K), res)
        db = init.init_from_genesis()
        for b in self.immutable:
            db = init.init_reapply_block(lcfg, b, db)
        ldb, _ = init.mk_ledger_db(db)
        if self.prev_applied:
            ldb._add_prev_applied(ldb.env, [block_real_point(b) for b in self.prev_applied])
        orig = ldb.validate_fork

        def counting(*a: Any) -> Any:
            self.validate_calls += 1
            return orig(*a)

        ldb.validate_fork = counting  # type: ignore[method-assign]
        return ldb

    def seed_prev_applied(self, blocks: list[_Block]) -> None:
        """Haskell applied these blocks before: ``validate`` reapplies them (Forker.hs:311-327)."""
        self.prev_applied += blocks
        self.ldb._add_prev_applied(self.ldb.env, [block_real_point(b) for b in blocks])

    async def add(self, b: _Block, punish: Any = None) -> tuple[bool, Any]:
        """``addBlock`` and one ``addBlockRunner`` round: ``(written, processed)``."""
        cdb = self.cdb
        promise = await add_block_async(cdb, punish if punish is not None else no_punishment(), b)
        msg = get_chain_sel_message(
            self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
        )
        await chain_sel_sync(cdb, msg)
        processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
        return await promise.block_written_to_disk(), await promise.block_processed()

    def tip_hash(self) -> bytes:
        return self.cdb.cdb_chain.read().ic_without_time.head().get_header_fields().hash  # type: ignore[no-any-return]

    def chain_hashes(self) -> list[bytes]:
        frag = self.cdb.cdb_chain.read().ic_without_time
        return [h.get_header_fields().hash for h in frag.to_oldest_first()]

    def events(self, since: int = 0) -> list[Any]:
        return [e.event for e in self.trace[since:] if isinstance(e, AddBlockTraceEvent)]

    def restart(self) -> list[bytes]:
        """Close the VolatileDB and the LedgerDB, reopen both over the same state and run
        ``initialChainSelection`` from the ImmutableDB tip; the selected chain's hashes.

        The LedgerDB's previously-applied set is in memory (lost on a restart in
        Haskell too); it is seeded again, since the golden ledger cannot fully
        validate the preview blocks.
        """
        self.vol.close_db()
        self.ldb.close_db()
        self.vol = self._open_vol()
        self.ldb = self._open_ledger_db()
        chain = asyncio.run(
            initial_chain_selection(
                self.imm,
                self.vol,
                self.ldb,
                lambda _ev: None,
                self.cfg,
                Var(initial_with_fingerprint({})),
            )
        )
        return [h.get_header_fields().hash for h in chain.to_oldest_first()]


def _open(n_volatile: int | None = None) -> tuple[CardanoChainDb, list[_Block]]:
    """A ChainDB on the replay of the immutable blocks; returns it and the blocks left to add.

    ``n_volatile`` keeps only the last ``n`` blocks for ChainSel (the rest are
    immutable); ``None`` is the 6.3b split at slot 89766608.
    """
    blocks, genesis, cut = _preview()
    if n_volatile is not None:
        cut = len(blocks) - n_volatile
    db = CardanoChainDb(blocks[:cut], genesis)
    db.seed_prev_applied(blocks[cut:])
    return db, blocks[cut:]


def _run(db: CardanoChainDb, blocks: list[_Block]) -> None:
    async def go() -> None:
        for b in blocks:
            await db.add(b)

    asyncio.run(go())


def _with_body(b: _Block, **changes: Any) -> _Block:
    """``b``'s header with body fields changed, re-encoded (a new hash; the KES signature is
    kept, so it would not validate, and it is never validated here).
    """
    body = replace(b.raw.body, **changes)
    return _Block(CardanoEra(b.era_index), mk_header(body, b.raw.sig))


# ---------------------------------------------------------------------------
# 1. Adoption
# ---------------------------------------------------------------------------


def test_chain_sel_adopts_the_haskell_chain_and_ends_in_haskells_praos_state() -> None:
    """148 preview blocks through ``addBlock``: each extends the selection, and the tip's
    ``PraosState`` is the one an 11.2.4 node wrote at slot 89771093.
    """
    db, volatile = _open()
    assert len(volatile) > 100
    n0 = len(db.trace)
    assert db.ldb.get_volatile_tip().header_state.header_state_tip.ann_tip_slot_no == 89766608
    assert _praos_of(db.ldb.get_volatile_tip()) == _praos_bytes("praos_state_89766608.cbor")
    _run(db, volatile)
    assert db.chain_hashes() == [b.get_header_fields().hash for b in volatile]
    tip = db.ldb.get_volatile_tip()
    assert _praos_of(tip) == (PREVIEW / "praos_state_89771093.cbor").read_bytes()
    added = [e for e in db.events(n0) if isinstance(e, AddedToCurrentChain)]
    assert [e.info.new_tip_point for e in added] == [block_real_point(b) for b in volatile]
    assert not [e for e in db.events(n0) if isinstance(e, SwitchedToAFork)]
    assert not [
        e
        for e in db.events(n0)
        if isinstance(e, AddBlockValidation) and isinstance(e.event, InvalidBlock)
    ]
    # slotToEpoch' of the tip over Haskell's summary: 86 400-slot epochs from slot 0.
    last = added[-1].info
    slot = _slot(volatile[-1])
    assert (last.new_tip_epoch, last.new_tip_slot_in_epoch) == divmod(slot, PREVIEW_EPOCH)
    assert last.new_tip_epoch == 1039
    # Every header was pipelined from a fresh Shelley state (no trap ever).
    st = db.cdb.cdb_tentative_state.read()
    assert st == db.cfg.pipelining.initial_tentative_header_state()
    assert db.validate_calls == len(volatile)


# ---------------------------------------------------------------------------
# 2. CDB-02: a block-number jump is rejected by validateCandidate
# ---------------------------------------------------------------------------


def test_a_block_number_jump_is_rejected_and_becomes_a_trap() -> None:
    db, volatile = _open(n_volatile=6)
    _run(db, volatile[:-1])
    tip, nxt = volatile[-2], volatile[-1]
    tip_no = tip.get_header_fields().block_no
    assert nxt.get_header_fields().block_no == tip_no + 1
    bad = _with_body(nxt, block_no=tip_no + 1000)
    bad_hdr = bad.get_header()
    assert bad.get_header().header_prev_hash() == nxt.get_header().header_prev_hash()
    chain_before = db.chain_hashes()
    punish = Punish()
    n0 = len(db.trace)

    async def add_bad() -> Any:
        return await db.add(bad, punish)

    asyncio.run(add_bad())
    events = db.events(n0)
    pipe = [e.event for e in events if isinstance(e, PipeliningEvent)]
    assert SetTentativeHeader(bad_hdr, RisingEdge()) in pipe
    assert TrapTentativeHeader(bad_hdr) in pipe
    invalid = [
        e.event
        for e in events
        if isinstance(e, AddBlockValidation) and isinstance(e.event, InvalidBlock)
    ]
    assert len(invalid) == 1
    err = invalid[0].error
    assert isinstance(err, ExtValidationErrorHeader)
    assert err.error == HeaderEnvelopeFailure(UnexpectedBlockNo(tip_no + 1, tip_no + 1000))
    assert invalid[0].point == block_real_point(bad)
    # The selection and cdbChain are unchanged; the block is known to be invalid.
    assert db.chain_hashes() == chain_before
    assert db.tip_hash() == tip.get_header_fields().hash
    assert bad_hdr.get_header_fields().hash in db.cdb.cdb_invalid.read().forget_fingerprint
    assert punish.enacted == [Invalidity.BlockItself]
    # The trap's state is kept (CS:1216-1226): block number tip + 1000, its issuer.
    raw = bad.raw
    assert db.cdb.cdb_tentative_state.read() == OneEraTentativeHeaderState(
        int(CONWAY),
        ShelleyTentativeHeaderState(
            tip_no + 1000, frozenset({HotIdentity(hash_key(raw.body.issuer_vk), raw.body.ocert.n)})
        ),
    )
    # Re-adding it: it was stored before it was validated, so ``isMember`` answers
    # first (CS:435-437, before the ``cdbInvalid`` arm at CS:438-447): ignored, no
    # second validation and no second punishment.
    n1, calls = len(db.trace), db.validate_calls
    asyncio.run(db.add(bad, punish))
    assert any(isinstance(e, IgnoreBlockAlreadyInVolatileDB) for e in db.events(n1))
    assert not any(isinstance(e, IgnoreInvalidBlock) for e in db.events(n1))
    assert db.validate_calls == calls
    assert punish.enacted == [Invalidity.BlockItself]
    # The real next header is adopted, not pipelined (below the trap's block number).
    n2 = len(db.trace)
    _run(db, [nxt])
    assert db.tip_hash() == nxt.get_header_fields().hash
    later = db.events(n2)
    assert [e for e in later if isinstance(e, AddedToCurrentChain)]
    assert not [e for e in later if isinstance(e, PipeliningEvent)]


# ---------------------------------------------------------------------------
# 3. CDB-M1 / STOR-IV-M1: a tiebreak and a restart
# ---------------------------------------------------------------------------


def _sibling_case(db: CardanoChainDb, volatile: list[_Block], b: _Block) -> list[Any]:
    """Add the chain up to ``A`` (the last block), then the sibling ``b``; the new events."""
    db.seed_prev_applied([b])
    _run(db, volatile)
    n0 = len(db.trace)
    _run(db, [b])
    return db.events(n0)


def test_a_higher_ocert_sibling_is_switched_to_and_kept_after_a_restart() -> None:
    db, volatile = _open(n_volatile=5)
    a = volatile[-1]
    ab = a.raw.body
    b = _with_body(a, ocert=replace(ab.ocert, n=ab.ocert.n + 1))
    assert b.get_header_fields().block_no == a.get_header_fields().block_no
    events = _sibling_case(db, volatile, b)
    sw = [e for e in events if isinstance(e, SwitchedToAFork)]
    assert len(sw) == 1
    assert sw[0].reason == SelectViewTiebreak(
        OneEraReasonForSwitch(int(CONWAY), HigherOCert(_comparing(ab.ocert.n, ab.ocert.n + 1)))
    )
    assert db.tip_hash() == b.get_header_fields().hash
    chain = db.restart()
    assert chain[-1] == b.get_header_fields().hash
    assert chain[:-1] == [x.get_header_fields().hash for x in volatile[:-1]]
    # The select view is read from B's stored header.
    stored = db.vol.get_block_component(BlockComponent.GET_HEADER, b.get_header_fields().hash)
    assert cs.select_view(None, stored) == cs.select_view(None, b.get_header())


def _comparing(ours: Any, cand: Any) -> Any:
    from vibe.cardano.consensus.protocol.abstract import Comparing

    return Comparing(ours, cand)


def _lower_vrf(b: _Block, slot_delta: int) -> _Block:
    """A sibling ``slot_delta`` slots after ``b`` whose tiebreak VRF output is 0 (the lowest)."""
    body = b.raw.body
    vrf = replace(body.vrf_res, output=bytes(64))
    return _with_body(b, slot_no=body.slot_no + slot_delta, vrf_res=vrf)


def test_a_lower_vrf_sibling_within_five_slots_is_switched_to_and_kept_after_a_restart() -> None:
    """Conway's ``RestrictedVRFTiebreaker 5``: three slots apart, the lower VRF wins."""
    db, volatile = _open(n_volatile=5)
    a = volatile[-1]
    b = _lower_vrf(a, 3)
    events = _sibling_case(db, volatile, b)
    sw = [e for e in events if isinstance(e, SwitchedToAFork)]
    assert len(sw) == 1
    reason = sw[0].reason
    assert isinstance(reason, SelectViewTiebreak)
    assert reason.reason.era_index == CONWAY and isinstance(reason.reason.reason, VRFTiebreak)
    assert db.tip_hash() == b.get_header_fields().hash
    chain = db.restart()
    assert chain[-1] == b.get_header_fields().hash


def test_six_slots_apart_there_is_no_switch_but_a_restart_sorts_by_the_unrestricted_order() -> (
    None
):
    """Six slots apart ``comparePraos (RestrictedVRFTiebreaker 5)`` is ``ShouldNotSwitch EQ``
    (Praos/Common.hs:139-151), so the selection stays ``A``. ``initialChainSelection``
    sorts the candidates with the total ``Ord`` (``sortCandidates``, CS:1146-1148), which
    is the *unrestricted* order, and takes the first valid one (CS:1160-1170): Haskell
    selects the lower-VRF sibling after a restart.
    """
    db, volatile = _open(n_volatile=5)
    a = volatile[-1]
    b = _lower_vrf(a, 6)
    events = _sibling_case(db, volatile, b)
    assert not [e for e in events if isinstance(e, (SwitchedToAFork, AddedToCurrentChain))]
    assert db.tip_hash() == a.get_header_fields().hash
    sv_a, sv_b = cs.select_view(None, a.get_header()), cs.select_view(None, b.get_header())
    assert cs.compare_select_views(sv_a, sv_b) == -1  # the Ord prefers B
    chain = db.restart()
    assert chain[-1] == b.get_header_fields().hash


def test_six_slots_apart_with_a_higher_vrf_the_tip_stays_before_and_after_a_restart() -> None:
    db, volatile = _open(n_volatile=5)
    a = volatile[-1]
    body = a.raw.body
    b = _with_body(a, slot_no=body.slot_no + 6, vrf_res=replace(body.vrf_res, output=b"\xff" * 64))
    events = _sibling_case(db, volatile, b)
    assert not [e for e in events if isinstance(e, (SwitchedToAFork, AddedToCurrentChain))]
    assert db.tip_hash() == a.get_header_fields().hash
    chain = db.restart()
    assert chain[-1] == a.get_header_fields().hash


# ---------------------------------------------------------------------------
# M7.0.14 condition 1: the tie cases of the power-loss run's regression boot
# ---------------------------------------------------------------------------
#
# The regression boot (``open_chain_db`` over the M7.0.14 evidence database, in
# scratch) selected the lower-VRF block of two same-slot blocks of different
# issuers at block 744 and kept the longer branch. These are the committed
# cases of that tie logic: ``comparePraos`` (Praos/Common.hs:125-166: the VRF
# compares under ``Down``, so the lower output wins; ``issueNo`` only for one
# issuer in one slot) as ``initialChainSelection`` (CS:115-180, ``curChain =
# Empty`` at the ImmutableDB tip) and ``chainSelectionForBlock`` use it.


def _issuer(b: _Block, byte: int) -> _Block:
    return _with_body(b, issuer_vk=VKey(bytes([byte]) * 32))


def _vrf(b: _Block, output: bytes) -> _Block:
    return _with_body(b, vrf_res=replace(b.raw.body.vrf_res, output=output))


def _hash(b: _Block) -> bytes:
    return b.get_header_fields().hash  # type: ignore[no-any-return]


def _restart_over(db: CardanoChainDb, blocks: list[_Block]) -> list[bytes]:
    """``blocks`` in the VolatileDB as a crash left them (never selected), then a restart."""
    db.seed_prev_applied(blocks)
    for b in blocks:
        db.vol.put_block(b)
    return db.restart()


@pytest.mark.parametrize("order", ["low-first", "high-first"])
def test_same_slot_siblings_of_two_issuers_on_an_empty_chain_the_lower_vrf_wins(
    order: str,
) -> None:
    """Two blocks in one slot after the ImmutableDB tip, of different issuers: the
    selection was empty, the candidates are one block each; equal length, no
    ``issueNo`` (two issuers), so the lower VRF output is selected, in either order.
    """
    db, volatile = _open(n_volatile=5)
    first = volatile[0]
    low = _vrf(_issuer(first, 0x11), bytes(64))
    high = _vrf(_issuer(first, 0x22), b"\xff" * 64)
    assert low.get_header_fields().slot == high.get_header_fields().slot
    assert low.raw.body.issuer_vk != high.raw.body.issuer_vk
    sv_low, sv_high = (
        cs.select_view(None, low.get_header()),
        cs.select_view(None, high.get_header()),
    )
    assert cs.compare_select_views(sv_low, sv_high) == 1
    pair = [low, high] if order == "low-first" else [high, low]
    assert _restart_over(db, pair) == [_hash(low)]


def test_a_five_block_branch_beats_a_single_sibling_that_sorts_first() -> None:
    """The longer chain wins whatever the tiebreak: a one-block sibling of the
    branch's first block, with the lowest VRF and a hash below the branch's,
    loses to the five-block branch (``compareChainDiffs``: length first).
    """
    db, volatile = _open(n_volatile=5)
    first = volatile[0]
    sibling = next(
        b
        for b in (_vrf(_issuer(first, i), bytes(64)) for i in range(1, 256))
        if _hash(b) < _hash(first)
    )
    chain = _restart_over(db, [sibling, *volatile])
    assert chain == [_hash(b) for b in volatile]
    assert _hash(sibling) not in chain


def test_tips_more_than_five_slots_apart_the_current_chain_stays_on_a_switch() -> None:
    """A two-block fork off the selected chain whose tip is 7 slots after the
    selected tip, with the lowest VRF: Conway's ``RestrictedVRFTiebreaker 5``
    does not compare the VRFs (``vrfArmed`` is false, so ``comparePraos`` answers
    ``ShouldNotSwitch EQ``, Praos/Common.hs:125-150, 159-162), so
    ``chainSelectionForBlock`` keeps the current chain (no switch, no
    extension traced).
    """
    db, volatile = _open(n_volatile=5)
    base, a1, a2 = volatile[-3], volatile[-2], volatile[-1]
    b1 = _issuer(a1, 0x33)
    b2 = _with_body(
        a2,
        prev_hash=_hash(b1),
        slot_no=a2.raw.body.slot_no + 7,
        issuer_vk=VKey(b"\x44" * 32),
        vrf_res=replace(a2.raw.body.vrf_res, output=bytes(64)),
    )
    assert b1.get_header_fields().block_no == a1.get_header_fields().block_no
    assert b2.get_header_fields().block_no == a2.get_header_fields().block_no
    assert _hash(base) == a1.raw.body.prev_hash
    db.seed_prev_applied([b1, b2])
    _run(db, volatile)
    n0 = len(db.trace)
    _run(db, [b1, b2])
    events = db.events(n0)
    assert not [e for e in events if isinstance(e, (SwitchedToAFork, AddedToCurrentChain))]
    assert db.tip_hash() == _hash(a2)
    assert db.chain_hashes() == [_hash(b) for b in volatile]


def test_the_select_view_is_the_headers() -> None:
    """``selectView`` of a stored Cardano header: block number and the Conway Praos view."""
    blocks, _genesis, _cut = _preview()
    hdr = blocks[-1].get_header()
    sv = cs.select_view(None, hdr)
    body = blocks[-1].raw.body
    assert sv == SelectView(
        body.block_no,
        HardForkTiebreakerView(
            int(CONWAY),
            cs.CARDANO_ERA_CHAIN_SEL[CONWAY].tiebreaker_view(None, hdr.header),
        ),
    )
    assert sv.sv_tiebreaker_view.view.ptv_tie_break_vrf == body.vrf_res.output


# ---------------------------------------------------------------------------
# 4. CDB-11: a block already in the VolatileDB
# ---------------------------------------------------------------------------


def test_re_adding_a_selected_block_is_ignored_without_validation() -> None:
    db, volatile = _open(n_volatile=3)
    _run(db, volatile)
    calls = db.validate_calls
    n0 = len(db.trace)
    _run(db, [volatile[-1]])
    assert any(isinstance(e, IgnoreBlockAlreadyInVolatileDB) for e in db.events(n0))
    assert db.validate_calls == calls
    assert db.tip_hash() == volatile[-1].get_header_fields().hash
