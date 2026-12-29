"""A chain-selection sink over module 6.6a's ChainSel library (plan module m7.0.11b).

**Test adapter only, never on the live path.** :class:`ChainSelLibrarySink`
satisfies :class:`~vibe.tools.conformance.chainsel_diff.VibeChainSelSink` with
vibe's ChainSel port (``vibe.cardano.storage.chain_db.chain_sel``) over vibe's
real ImmutableDB and VolatileDB (on disk, in a temporary directory), a V2
LedgerDB on the Cardano ``ExtLedgerState`` and the Cardano Praos chain order.
It answers one question before the C2 cutover (m7.6.9): does the library that
replaces the legacy ChainDB select Haskell's tip on Cardano blocks?

What is real and what stands in:

* **Chain selection**: the library, unchanged: ``add_block_async`` then one
  ``chain_sel_sync`` round per block (what ``addBlockRunner`` does, plan
  module 6.7), and ``get_tip_point`` after it.
* **Chain order**: ``selectView`` of the Conway header (block number, then
  ``PraosTiebreakerView``: :func:`vibe.cardano.consensus.shelley.block.select_view`
  on the typed header), ``preferCandidate`` of ``SelectView`` over the Praos
  ``ChainOrder`` with the later era's flavour (``RestrictedVRFTiebreaker 5``
  from Conway) and ``compare`` with the unrestricted ``Ord`` for sorting, as
  the HFC does between Shelley-based eras (``SameTiebreakerAcrossEras``,
  Cardano/CanHardFork.hs:176-184; HardFork/Combinator/Protocol/ChainSel.hs).
* **Ledger and header validation behind the LedgerDB forker**: the real
  ``ExtLedgerApplyBlock`` (m7.6.3b) over the real HFC tick and
  ``applyHelper`` (m7.3.13b), from ``protocolInfoCardano``'s genesis
  ``ExtLedgerState`` of the frozen genesis files: the HFC ledger view
  (``protocolLedgerView``), ``validateHeader`` with the envelope checks and
  Praos ``updateChainDepState`` (``validateKESSignature`` then
  ``validateVRFSignature``, the nonces ticked at the epoch boundary).
  The Conway era ledger (``IsLedger``/``ApplyBlock`` of ``ShelleyBlock``,
  m7.4.25, with BBODY m7.4.22 and LEDGERS behind it) was not on this
  module's base; it still installs the test fake ``EnvelopeOnlyEraLedger``
  (m7.4.25's rename of the old placeholder; switching to the real era ledger
  is held off, owner m7.0.11 part b, milestones S0/S4; no TICK,
  no BBODY), with ``blockMatchesHeader`` (m7.3.8c, the body hash against the
  header's) in front of it under ``validate=True``: the one BBODY check a
  same-hash body mutation trips that exists here (BBODY's
  ``InvalidBodyHashBBODY``; its ``WrongBlockBodySizeBBODY`` is not modelled).
  ``validate=False`` instead accepts every block (``tick_then_reapply``, no
  check at all), to tell a chain-selection disagreement from a missing
  validator.
* **Adapter simplifications that cannot move the tip**: diffusion
  pipelining is ``DisableDiffusionPipelining`` (the tentative header only
  feeds tentative followers, and there are none; ``getTipPoint`` reads
  ``cdbChain``); nothing is copied to the ImmutableDB (``copyToImmutableDB``
  is 6.7's background thread; chain selection reads ``getCurrentChain``, the
  newest ``k`` headers, either way), so no restart is compared.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel``
(``chainSelSync`` ChainSel.hs:419-485, ``chainSelectionForBlock`` :618-705,
``validateCandidate`` :1292-1370), ``addBlockAsync`` and ``getTipPoint``
(ChainDB/API.hs).
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["ChainSelLibrarySink", "cardano_chain_sel_config"]


# ---------------------------------------------------------------------------
# The Cardano block as the LedgerDB's ``ApplyBlock`` reads it
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _HardForkBlock:
    """``HardForkBlock (OneEraBlock xs)`` of a stored block: its era, the era's
    ``ShelleyBlock`` and ``getHeader``, as ``tick_then_*`` and the HFC read it.
    """

    era_index: int
    block: Any

    def get_header(self) -> Any:
        from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
        from vibe.cardano.consensus.shelley.block import get_header

        return HardForkHeader(self.era_index, get_header(self.block))

    def get_header_fields(self) -> Any:
        return self.get_header().get_header_fields()

    def needed_tx_ins_for_block(self) -> frozenset[Any]:
        """``neededTxInsForBlock``: the frozen blocks carry no transaction (asserted on decode)."""
        return frozenset()


def _hard_fork_block(disk: Any) -> _HardForkBlock:
    """The consensus block of a stored ``CardanoDiskBlock`` (``decodeDisk`` of the HFC block)."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
    from vibe.cardano.consensus.shelley.block import mk_shelley_block
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.serialization.cardano_block import decode_disk_block_bytes

    cb = decode_disk_block_bytes(disk.raw)
    era = ERA_NAMES[cb.era_index]
    raw = decode_full(lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), cb.raw)
    body = raw.block_body
    n = len(getattr(body, "abb_tx_bodies", getattr(body, "tx_bodies", ())))
    if n:
        raise NotImplementedError("a block with transactions needs neededTxInsForBlock (m7.4.25)")
    return _HardForkBlock(cb.era_index, mk_shelley_block(raw))


@dataclass(frozen=True, slots=True)
class _BodyHashLedger:
    """The Conway era ledger stand-in: ``EnvelopeOnlyEraLedger`` with ``blockMatchesHeader`` in front.

    Under a validating policy a block whose body hash is not its header's is
    the era's ``LedgerErr`` (BBODY's ``InvalidBodyHashBBODY``, cardano-ledger
    Shelley/Rules/Bbody.hs); otherwise the placeholder applies the block
    without the ledger rules. Test adapter only.
    """

    inner: Any

    def apply_chain_tick_ledger_result(self, evs: Any, cfg: Any, slot: int, st: Any) -> Any:
        return self.inner.apply_chain_tick_ledger_result(evs, cfg, slot, st)

    def apply_block_ledger_result_with_validation(
        self, policy: Any, evs: Any, cfg: Any, blk: Any, st: Any
    ) -> Any:
        from vibe.cardano.consensus.shelley.block import block_matches_header, get_header
        from vibe.cardano.ledger.small_steps import ValidateNone

        if not isinstance(policy, ValidateNone) and not block_matches_header(
            get_header(blk.block), blk.block
        ):
            return ("InvalidBodyHashBBODY", bytes(blk.get_header_fields().hash).hex())
        return self.inner.apply_block_ledger_result_with_validation(policy, evs, cfg, blk, st)


class _CardanoApplyBlock:
    """The LedgerDB's ``ApplyBlock`` over stored blocks: decode, then the real
    ``ExtLedgerApplyBlock`` with the era-ledger stand-in installed.

    ``validate=False`` runs ``tick_then_reapply`` for ``tick_then_apply`` too:
    every block is accepted, nothing is checked.
    """

    def __init__(self, ext_cfg: Any, *, validate: bool) -> None:
        from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
        from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock
        from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger

        self._inner = ExtLedgerApplyBlock(ext_cfg)
        self._validate = validate
        self._ledgers = {CardanoEra.CONWAY: _BodyHashLedger(EnvelopeOnlyEraLedger("Conway"))}
        self._cache: dict[bytes, _HardForkBlock] = {}

    @property
    def ledger_error(self) -> type[Exception]:
        return self._inner.ledger_error

    def _blk(self, disk: Any) -> _HardForkBlock:
        key = bytes(disk.raw)
        b = self._cache.get(key)
        if b is None:
            b = self._cache[key] = _hard_fork_block(disk)
        return b

    def get_tip(self, state: Any) -> Any:
        return self._inner.get_tip(state)

    def get_block_key_sets(self, blk: Any) -> Any:
        return self._inner.get_block_key_sets(self._blk(blk))

    def tick_then_apply(self, evs: Any, blk: Any, state: Any, values: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator.ledger import with_era_ledgers

        with with_era_ledgers(self._ledgers):
            if self._validate:
                return self._inner.tick_then_apply(evs, self._blk(blk), state, values)
            return self._inner.tick_then_reapply(evs, self._blk(blk), state, values)

    def tick_then_reapply(self, evs: Any, blk: Any, state: Any, values: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator.ledger import with_era_ledgers

        with with_era_ledgers(self._ledgers):
            return self._inner.tick_then_reapply(evs, self._blk(blk), state, values)


# ---------------------------------------------------------------------------
# The Cardano chain order (``selectView``, ``preferCandidate``, ``compare``)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _EraTiebreaker:
    """``HardForkTiebreakerView``: the era with its ``PraosTiebreakerView``."""

    era: int
    view: Any


@dataclass(slots=True)
class _SelectViews:
    """``selectView`` of stored Shelley-based headers, decoded once per hash."""

    cache: dict[bytes, Any] = field(default_factory=dict)

    def __call__(self, _bcfg: Any, hdr: Any) -> Any:
        from vibe.cardano.binary.decoder import decode_full
        from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES, CardanoEra
        from vibe.cardano.consensus.protocol.abstract import SelectView
        from vibe.cardano.consensus.shelley.block import mk_shelley_header, select_view
        from vibe.cardano.ledger.eras import block as lb
        from vibe.cardano.protocol.praos.header import decode_header

        sv = self.cache.get(hdr.hash)
        if sv is None:
            era = hdr.disk_tag - 1
            if era < CardanoEra.BABBAGE:
                raise NotImplementedError(f"selectView of a {ERA_NAMES[era]} header (TPraos/PBFT)")
            raw = decode_full(lb.era_version(ERA_NAMES[era]), "Header", decode_header, hdr.raw)
            inner = select_view(mk_shelley_header(raw))
            sv = SelectView(inner.sv_block_no, _EraTiebreaker(era, inner.sv_tiebreaker_view))
            self.cache[hdr.hash] = sv
        return sv


def _compare_select_views(a: Any, b: Any) -> int:
    """``compare`` on the HFC select view: block number, then the Praos ``Ord`` (unrestricted)."""
    from vibe.cardano.consensus.protocol.abstract import compare_select_view
    from vibe.cardano.consensus.protocol.praos_common import compare_tiebreaker_views

    return compare_select_view(lambda x, y: compare_tiebreaker_views(x.view, y.view), a, b)


def _prefer_candidate(ours: Any, cand: Any) -> Any:
    """``preferCandidate`` on ``SelectView``: longer wins; a tie goes to ``comparePraos``
    with the later era's ``VRFTiebreakerFlavor`` (Shelley/Ledger/Config.hs:86-93).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.protocol.abstract import SelectView, prefer_candidate_select_view
    from vibe.cardano.consensus.protocol.praos_common import PRAOS_CHAIN_ORDER
    from vibe.cardano.consensus.shelley.block import shelley_vrf_tiebreaker_flavor

    flavor = shelley_vrf_tiebreaker_flavor(
        max(ours.sv_tiebreaker_view.era, cand.sv_tiebreaker_view.era) < CardanoEra.CONWAY
    )
    return prefer_candidate_select_view(
        PRAOS_CHAIN_ORDER,
        flavor,
        SelectView(ours.sv_block_no, ours.sv_tiebreaker_view.view),
        SelectView(cand.sv_block_no, cand.sv_tiebreaker_view.view),
    )


def cardano_chain_sel_config(k: int, epoch_length: int) -> Any:
    """The :class:`~vibe.cardano.storage.chain_db.chain_sel.ChainSelConfig` of stored Cardano blocks.

    ``mkHeaderWithTime`` and ``slotToEpoch`` only feed ``cdbChain``'s
    ``icWithTime`` and the trace; with every era starting at slot 0 they are
    the slot itself and ``divmod`` by ``epoch_length``.
    """
    from fractions import Fraction

    from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
        DisableDiffusionPipelining,
    )
    from vibe.cardano.consensus.blockchain_time import RelativeTime
    from vibe.cardano.consensus.header_validation import HeaderWithTime
    from vibe.cardano.storage.chain_db.chain_sel import ChainSelConfig

    return ChainSelConfig(
        k=k,
        block_config=None,
        select_view=_SelectViews(),
        compare_select_views=_compare_select_views,
        prefer_candidate=_prefer_candidate,
        header_to_is_ebb=lambda h: h.header_is_ebb() is not None,
        get_header=lambda b: b.get_header(),
        pipelining=DisableDiffusionPipelining(),
        mk_header_with_time=lambda _st, h: HeaderWithTime(
            h, RelativeTime(Fraction(h.get_header_fields().slot))
        ),
        slot_to_epoch=lambda _st, slot: divmod(slot, epoch_length),
    )


# ---------------------------------------------------------------------------
# The sink
# ---------------------------------------------------------------------------


def _err_path(e: Any) -> tuple[str, ...]:
    """The first three constructors of an ``ExtValidationError`` (through ``.error``).

    By Haskell's constructor names: a vibe class named otherwise (vibe's
    ``HeaderEnvelopeFailure`` is the ``HeaderEnvelopeError`` constructor of
    ``HeaderError``) is renamed as :func:`~vibe.tools.conformance.blockdiff.vibe_err_path`
    renames it (M7.0.11c: the re-signed envelope mutations are the first
    chain-selection scenarios whose invalid block fails the envelope).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkLedgerErrorFromEra
    from vibe.tools.conformance.blockdiff import _VIBE_NAMES

    out: list[str] = []
    while e is not None and len(out) < 3:
        name = type(e).__name__
        out.append(_VIBE_NAMES.get(name, name))
        if isinstance(e, HardForkLedgerErrorFromEra):
            out.append(e.era.name.lower())
            break
        e = getattr(e, "error", None)
    return tuple(out[:3])


def _unnest(hdr: Any) -> tuple[object, bytes]:
    from vibe.cardano.storage.cardano_disk import CardanoNestedCtxt

    return CardanoNestedCtxt(hdr.disk_tag, 0), hdr.raw


class ChainSelLibrarySink:
    """:class:`~vibe.tools.conformance.chainsel_diff.VibeChainSelSink` over module 6.6a's ChainSel.

    ``config`` is the node configuration of the frozen genesis
    (``devnet-conway-forks/env/configuration.yaml``); ``validate`` selects the
    validation behind the LedgerDB forker (module docstring). ``events`` and
    :meth:`invalid` expose the trace and ``cdbInvalid`` for diagnosis.
    """

    def __init__(self, config: Path, *, validate: bool = True) -> None:
        from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
        from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
            read_cardano_protocol_params,
        )
        from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents, ExtLedgerCfg
        from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
        from vibe.cardano.node.cardano_config import build_node_configuration
        from vibe.cardano.storage.chain_db.chain_sel_types import InternalChain
        from vibe.cardano.storage.chain_db.types import ChainDbEnv
        from vibe.cardano.storage.fs.api import MountPoint
        from vibe.cardano.storage.fs.io import io_has_fs
        from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
        from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
        from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
        from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
        from vibe.cardano.storage.ledger_db import ext_ledger as xl
        from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
        from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
        from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
        from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
        from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
        from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
        from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db

        npc = build_node_configuration(["run", "--config", str(config)])
        params = read_cardano_protocol_params(npc.protocol_config)
        info = protocol_info_cardano(io_has_fs(MountPoint(str(config.parent))), params)
        sg = params.cardano_ledger_transition_config.shelley_genesis
        k = int(sg.sg_security_param)
        epoch_length = int(sg.sg_epoch_length)
        self.k = k

        self._tmp = tempfile.TemporaryDirectory(prefix="vibe-chainsel-lib-")
        root = Path(self._tmp.name)
        for d in ("immutable", "volatile"):
            (root / d).mkdir()
        imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=io_has_fs(MountPoint(str(root / "immutable"))),
                chunk_info=simple_chunk_info(epoch_length),
                codec_config=CardanoImmutableCodec(),
                spawn=lambda _fn: None,
            )
        )
        vol = open_volatile_db(
            VolatileDbArgs(
                check_integrity=lambda _b: True,
                codec=CardanoVolatileCodec(),
                has_fs=io_has_fs(MountPoint(str(root / "volatile"))),
            )
        )
        self._imm, self._vol = imm, vol

        ext0 = info.pinfo_init_ledger
        cur = ext0.ledger_state.current.current_state
        values = dict(xl.iter_values(getattr(cur, "shelley_ledger_tables", None)))
        genesis = xl._forget_ledger_tables(ext0)  # forgetLedgerTables
        ops = _CardanoApplyBlock(ExtLedgerCfg(info.pinfo_config), validate=validate)

        def resolve(rp: Any) -> Any:
            # ``ldbResolveBlock``: ``getAnyKnownBlock`` of the ChainDB's DBs.
            from vibe.cardano.storage.chain_db.follower_impl import get_any_known_block_component
            from vibe.cardano.storage.immutable_db.api import BlockComponent

            return get_any_known_block_component(imm, vol, BlockComponent.GET_BLOCK, rp)

        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=k,
            ledger_db_cfg=ops,
            ledger_db_cfg_compute_ledger_events=ComputeLedgerEvents.OmitLedgerEvents,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=lambda: (genesis, values),
            lgr_backend_args=InMemoryArgs(upgrade=xl.upgrade_tables),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)
        init = V2InitDB(args, resolve, praos_get_volatile_suffix(k), res)
        self._ldb, _ = init.mk_ledger_db(init.init_from_genesis())

        self.events: list[Any] = []
        cfg = cardano_chain_sel_config(k, epoch_length)
        frag: AnchoredFragment[Any] = AnchoredFragment.empty(ANCHOR_GENESIS)
        # M7.6.7b's one ChainDbEnv (it replaced ChainSel's test-only record):
        # the follower env over the same stores, the tentative state from the
        # pipelining config, empty cdbInvalid (fingerprint 0) and an ongoing
        # starvation, as the record had.
        self.cdb: Any = ChainDbEnv(
            immutable_db=imm,
            volatile_db=vol,
            ledger_db=self._ldb,
            unnest=_unnest,
            top_level_config=cfg,
            chain=InternalChain(frag, frag),
            tracer=self.events.append,
            blocks_to_add_size=4,
        )

    def add_block(self, block_cbor: bytes) -> None:
        """``addBlockAsync`` then one ``addBlockRunner`` round, synchronously."""
        asyncio.run(self._add(block_cbor))

    async def _add(self, block_cbor: bytes) -> None:
        from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
        from vibe.cardano.storage.chain_db.api import no_punishment
        from vibe.cardano.storage.chain_db.chain_sel import add_block_async, chain_sel_sync
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            get_chain_sel_message,
            processed_chain_sel_message,
        )

        cdb = self.cdb
        blk = decode_cardano_disk_block(block_cbor)
        promise = await add_block_async(cdb, no_punishment(), blk)
        msg = get_chain_sel_message(
            self.events.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
        )
        await chain_sel_sync(cdb, msg)
        processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
        await promise.block_processed()

    def tip(self) -> Any:
        """``getTipPoint`` with the tip header's block number, as ``vibe.cardano.network.block.Tip``."""
        from vibe.cardano.network.block import TIP_GENESIS, Point, Tip
        from vibe.cardano.storage.chain_db.query import get_tip_point

        frag = self.cdb.cdb_chain.read().ic_without_time
        p = get_tip_point(self.cdb)
        if frag.null():
            if getattr(p, "slot", None) is None:
                return TIP_GENESIS
            raise AssertionError("the chain is never empty after a block was selected")
        return Tip(Point(p.slot, p.hash), frag.head().get_header_fields().block_no)

    def invalid(self) -> dict[str, Any]:
        """``cdbInvalid``: hash hex to the invalidity reason."""
        inv = self.cdb.cdb_invalid.read().forget_fingerprint
        return {bytes(h).hex(): i.invalid_block_reason for h, i in inv.items()}

    def invalid_paths(self) -> dict[str, tuple[str, ...]]:
        """``cdbInvalid`` as the frozen outcomes name it: hash hex to the error's first
        three constructors (``HaskellFinal.invalid``), the era in lower case after
        ``HardForkLedgerErrorFromEra``.
        """
        return {h: _err_path(e) for h, e in self.invalid().items()}

    def close(self) -> None:
        """Close the DBs and remove the temporary directory."""
        for db in (self._vol, self._imm):
            db.close_db()
        self._tmp.cleanup()
