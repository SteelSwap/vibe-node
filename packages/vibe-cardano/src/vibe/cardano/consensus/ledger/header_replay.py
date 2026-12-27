"""Interim (M7.3.14b): a Mithril boot's ``HeaderState``, from the ledger snapshot and the
ImmutableDB headers after it.

The legacy boot of a Mithril-restored database (``node.run._legacy_async_init``)
does not open the LedgerDB yet (M7.6.9, C2). Until it does, this module gives it
the chain-dependent state the Haskell node would hold after
``LedgerDB.initialize``:

1. **Which snapshot.** ``initialize``'s ``tryNewestFirst`` itself
   (:func:`vibe.cardano.storage.ledger_db.api.initialize`, plan module 6.4b)
   lists ``ledger/`` newest number first and skips, with an
   ``InvalidSnapshot`` trace each, a snapshot named after a slot past the
   ImmutableDB tip (``InitFailureTooRecent``), one with no or a foreign
   ``meta``, and one whose ``state`` does not decode (a v2 snapshot of
   cardano-node 11.3 included: ``UnknownSnapshotEncodingVersion``), whose
   ``tables`` CRC does not match, or whose state is at ``Origin``. The steps
   follow ``loadSnapshot`` (V2/InMemory.hs:227-275) except that the ``tables``
   are only CRC-checked, not decoded (the legacy boot reads no UTxO from them;
   decoding them is the LedgerDB's, 6.9), and no snapshot is deleted (the
   legacy stake and delegation readers still read ``ledger/``). A ``state``
   or ``tables`` file that is missing or cannot be read is no snapshot
   failure: its ``OSError`` stops the boot, as Haskell's ``withFile`` throws
   ``FsError`` out of ``initialize``; only a decoder error skips.
2. **No usable snapshot.** Haskell then replays from genesis
   (``initFromGenesis``, API.hs:590-606). vibe-node cannot replay Byron or the
   TPraos eras (DEFER-LOW, M7.3.18), so :class:`NoUsableLedgerSnapshot` is
   raised, naming every skipped snapshot and why, and the boot stops (Elder's
   decision of 2026-12-26; Haskell 11.2.4 has no switch to start without a
   ledger view). Recorded in ``docs/specs/gaps/consensus.md``.
3. **The replay.** From the snapshot's ``AnnTip``, every ImmutableDB header
   after it is re-applied to the ``HeaderState`` the way
   ``reapplyBlockLedgerResult`` (Ledger/Extended.hs:386-400) does it:
   ``tickHeaderState`` then ``revalidateHeader`` (HeaderValidation.hs:232-245,
   544-560), here through the ported hard fork protocol
   (:func:`vibe.cardano.consensus.hardfork.combinator.protocol.tick` and
   ``reupdate``) and so Praos's ``tickChainDepState`` (one rotation per
   ``isNewEpoch``) and ``reupdateChainDepState`` (Praos.hs:442-468, 506-538).
   The ``EpochInfo`` is the one the HFC's ``tick`` builds
   (``epochInfoPrecomputedTransitionInfo``, HardFork/Combinator/Protocol.hs:
   198-240) from the snapshot's ledger telescope and the transition the ticked
   ledger would carry (``mostRecentTransitionInfo``, Ledger.hs:165-205): the
   snapshot's, with ``TransitionUnknown``'s ledger tip moved to the previous
   replayed block, as reapplying that block moves it. Never ``slot //
   epoch_length`` (BHFC-3). A start point the ImmutableDB does not hold is
   ``replayStartingWith``'s "Critical invariant violation" (API.hs:687-692,
   :class:`~vibe.cardano.storage.ledger_db.api.StreamCorruptedError`), and a
   header of an era other than Conway stops the replay
   (:class:`NonConwayHeaderInReplay`; TPraos is M7.3.18).
4. **The legacy state.** :func:`legacy_praos_state_of` converts the result to
   the legacy ``consensus.praos_state.PraosState`` the live ChainDB still runs
   (M7.6.9 replaces it): the nonces only, ``current_epoch`` by the legacy
   ``slot // epoch_length``, so on preprod the live legacy nonce stays wrong
   until M7.3.17b / M7.6.9 (gap entry in ``docs/specs/gaps/consensus.md``).

Only the header half of the replay is done; the ledger state stays the
snapshot's (the era ledger is M7.4.25's). That is enough for the
``HeaderState``: Praos's tick carries the ledger view without reading it, and
``reupdateChainDepState`` does not take one; so the ledger view handed to the
tick here is a placeholder. What a header-only replay cannot see is a
transition to the next era becoming known inside the suffix (a ledger rule);
a header of that era fails closed instead.

Haskell has no header-only replay: the LedgerDB replays whole blocks
(``replayStartingWith``). Everything here is legacy-boot-only and is deleted
by the ChainDB cutover (M7.6.9), whose LedgerDB ``open_db`` (6.4c) replays the
ImmutableDB the Haskell way; the names are in
``packages/vibe-cardano/tests/storage/chain_db/c2_cutover_manifest.toml``.
"""

from __future__ import annotations

import logging
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from typing import Any

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, DecoderError, Version
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, block_tag_of_era, era_name
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator.block import OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkLedgerConfig,
    HardForkState,
    TransitionInfo,
    TransitionUnknown,
    most_recent_transition_info,
)
from vibe.cardano.consensus.header_validation import AnnTip, HeaderState
from vibe.cardano.consensus.ledger.snapshot import (
    CardanoExtLedgerState,
    CardanoHeaderState,
    decode_ext_ledger_state,
)
from vibe.cardano.consensus.shelley.block import protocol_header_view
from vibe.cardano.network.block import Origin
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.storage.immutable_db.api import BlockComponent, ImmutableDB, Tip, tip_to_point
from vibe.cardano.storage.immutable_db.stream import NextItem, stream_api_with
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailureGenesis,
    InitFailureRead,
    InitLog,
    MetadataBackendMismatch,
    ReadMetadataError,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
    ReadSnapshotIsLegacy,
    SnapshotFailure,
    initialize,
)
from vibe.cardano.storage.ledger_db.ext_ledger import hard_fork_get_tip
from vibe.cardano.storage.ledger_db.snapshots import (
    InvalidSnapshot,
    SnapshotBackend,
    SnapshotManager,
    SnapshotMetadata,
    crc_of_concat,
    default_list_snapshots,
    load_snapshot_metadata,
    show_fs_path,
    snapshot_to_dir_path,
    snapshot_to_metadata_path,
    snapshot_to_state_path,
    snapshot_to_tables_path,
)

__all__ = [
    "NoUsableLedgerSnapshot",
    "NonConwayHeaderInReplay",
    "SnapshotBoot",
    "SnapshotSkipped",
    "boot_header_state",
    "legacy_praos_state_of",
]

logger = logging.getLogger(__name__)

_CONWAY = CardanoEra.CONWAY
_CONWAY_DISK_TAG = block_tag_of_era(_CONWAY)
_CONWAY_VERSION = Version(ERA_PROT_VER_LOW[era_name(_CONWAY)])
"""A Conway header decodes at Conway's ``eraProtVerLow`` (``decodeShelleyHeader``)."""

_CRC_CHUNK = 1 << 20


# ---------------------------------------------------------------------------
# Results and failures
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotSkipped:
    """One snapshot ``initialize`` skipped: its ``InvalidSnapshot`` trace, and the
    exception behind a read failure (``None`` for the others).
    """

    snapshot: DiskSnapshot
    failure: SnapshotFailure
    error: BaseException | None

    def reason(self) -> str:
        """The failure as one line, the exception's type and text when there is one."""
        if self.error is not None:
            return f"{type(self.error).__name__}: {self.error}"
        return repr(self.failure)


class NoUsableLedgerSnapshot(RuntimeError):
    """No ledger snapshot in ``ledger/`` can start the node.

    Haskell would replay from genesis (``tryNewestFirst acc []``,
    Storage/LedgerDB/API.hs:590-606); vibe-node cannot replay Byron or the
    TPraos eras, so the boot stops here and names each snapshot it skipped.
    ``__cause__`` is the decoder error of the newest skipped snapshot that had
    one (an ``UnknownSnapshotEncodingVersion`` for a v2 snapshot); a snapshot
    skipped without one (too recent, no ``meta``, a bad CRC) is passed over,
    so the cause may be an older snapshot's.
    """

    def __init__(self, skipped: tuple[SnapshotSkipped, ...], *, why: str = "") -> None:
        self.skipped = skipped
        listed = "; ".join(f"{_name(s.snapshot)}: {s.reason()}" for s in skipped)
        detail = why or (f"skipped {listed}" if skipped else "ledger/ holds no snapshot")
        super().__init__(
            "no usable ledger snapshot to start from (vibe-node cannot replay from "
            f"genesis): {detail}"
        )


class NonConwayHeaderInReplay(RuntimeError):
    """A header of another era than Conway in the ImmutableDB after the snapshot.

    The header-only replay runs Praos for Conway only; the TPraos eras are
    M7.3.18 and Dijkstra is the upgrade track. Fails closed.
    """


@dataclass(frozen=True, slots=True)
class SnapshotBoot:
    """What the Mithril boot starts from.

    Attributes:
        snapshot: The snapshot ``initialize`` loaded.
        ext_ledger_state: Its ``ExtLedgerState`` as read (ledger, header and
            Peras state at the snapshot's tip).
        header_state: The ``HeaderState`` after the ImmutableDB headers after
            the snapshot's tip were re-applied: the ImmutableDB tip's.
        replayed: How many headers were re-applied.
        init_log: ``initialize``'s ``InitLog``.
        skipped: The snapshots skipped before it.
        randomness_stabilisation_window: Conway's
            ``praosRandomnessStabilisationWindow`` (``ceiling (4k/f)``, exact),
            for :func:`legacy_praos_state_of`.
    """

    snapshot: DiskSnapshot
    ext_ledger_state: CardanoExtLedgerState
    header_state: CardanoHeaderState
    replayed: int
    init_log: InitLog
    skipped: tuple[SnapshotSkipped, ...]
    randomness_stabilisation_window: int


def _name(ds: DiskSnapshot) -> str:
    return str(ds.ds_number) if ds.ds_suffix is None else f"{ds.ds_number}_{ds.ds_suffix}"


# ---------------------------------------------------------------------------
# initFromSnapshot: the steps of loadSnapshot that give the ExtLedgerState
# ---------------------------------------------------------------------------


def _crc_of_file(path: Path) -> int:
    crc = 0
    with path.open("rb") as f:
        while chunk := f.read(_CRC_CHUNK):
            crc = zlib.crc32(chunk, crc)
    return crc


@dataclass(slots=True)
class _Replay:
    """The replayed state: the ``HeaderState`` and the transition the ledger would carry.

    ``initReapplyBlock`` folds this over the ImmutableDB headers.
    """

    header_state: CardanoHeaderState
    transition: TransitionInfo
    ledger_telescope: HardForkState[None]
    replayed: int


class _HeaderReplayInit:
    """The ``InitDB`` that :func:`initialize` drives: snapshot read and header reapply.

    Haskell: the V2 ``InitDB`` (``initFromSnapshot = loadSnapshot``,
    ``initReapplyBlock``; Storage/LedgerDB/V2.hs), header half only.
    """

    def __init__(
        self,
        ledger_dir: Path,
        consensus_cfg: hfp.HardForkConsensusConfig,
        ledger_cfg: HardForkLedgerConfig,
        errors: dict[DiskSnapshot, BaseException],
    ) -> None:
        from vibe.cardano.storage.fs.api import MountPoint
        from vibe.cardano.storage.fs.io import io_has_fs

        self._dir = ledger_dir
        self._fs = io_has_fs(MountPoint(str(ledger_dir)))
        self._consensus_cfg = consensus_cfg
        self._ledger_cfg = ledger_cfg
        self._errors = errors
        self.loaded: tuple[DiskSnapshot, CardanoExtLedgerState] | None = None

    def _file(self, fs_path: Any) -> Path:
        return self._dir / show_fs_path(fs_path)

    def init_from_genesis(self) -> _Replay:
        raise NoUsableLedgerSnapshot(())  # filled in by boot_header_state

    def init_from_snapshot(self, ds: DiskSnapshot) -> SnapshotFailure | tuple[_Replay, Any]:
        """``loadSnapshot`` (V2/InMemory.hs:227-275), steps 1-5 and the CRC of step 7."""
        from vibe.cardano.consensus.block.real_point import RealPoint

        if self._fs.does_file_exist(snapshot_to_dir_path(ds)):
            return InitFailureRead(ReadSnapshotIsLegacy())
        meta_path = show_fs_path(snapshot_to_metadata_path(ds))
        meta = load_snapshot_metadata(self._fs, ds)
        if not isinstance(meta, SnapshotMetadata):
            return InitFailureRead(ReadMetadataError(meta_path, meta))
        if meta.snapshot_backend is not SnapshotBackend.UTXOHD_MEM:
            return InitFailureRead(ReadMetadataError(meta_path, MetadataBackendMismatch()))
        state_file = self._file(snapshot_to_state_path(ds))
        tables_file = self._file(snapshot_to_tables_path(ds))
        # A missing or unreadable file is not a snapshot failure: Haskell's
        # readIncremental opens it with withFile (Util/CBOR.hs:206-207), whose
        # FsError escapes the ExceptT, so initialize and the ChainDB open stop
        # (V2.hs:97-106 has no try). Only a decoder failure is ReadSnapshotFailed.
        data = state_file.read_bytes()
        try:
            ext = decode_ext_ledger_state(data)
        except DecoderError as exc:
            self._errors[ds] = exc
            return InitFailureRead(ReadSnapshotFailed(f"{type(exc).__name__}: {exc}"))
        # pointToWithOriginRealPoint (castPoint (getTip extLedgerSt)): the ledger
        # state's tip (GetTip (ExtLedgerState blk), Ledger/Extended.hs:164-165),
        # which on any snapshot Haskell wrote is the header state's AnnTip.
        tip = hard_fork_get_tip(ext.ledger_state)
        if isinstance(tip, Origin):
            return InitFailureGenesis()
        crc_tables = _crc_of_file(tables_file)
        if crc_of_concat(zlib.crc32(data), crc_tables) != meta.snapshot_checksum:
            return InitFailureRead(ReadSnapshotDataCorruption())
        self.loaded = (ds, ext)
        transition = most_recent_transition_info(self._ledger_cfg, ext.ledger_state)
        lst = ext.ledger_state
        telescope = HardForkState(lst.past, Current(lst.current.current_start, None))
        return (
            _Replay(ext.header_state, transition, telescope, 0),
            RealPoint(tip.slot, tip.hash),
        )

    def init_reapply_block(self, _cfg: Any, hdr: Any, db: _Replay) -> _Replay:
        """``reapplyBlockLedgerResult``'s header half (Ledger/Extended.hs:386-400)."""
        return _reapply_header(self._consensus_cfg, hdr, db)

    def current_tip(self, db: _Replay) -> Any:
        return db.header_state.header_state_tip

    def mk_ledger_db(self, db: _Replay) -> Any:  # pragma: no cover - not used by initialize
        raise NotImplementedError


def _reapply_header(consensus_cfg: hfp.HardForkConsensusConfig, hdr: Any, db: _Replay) -> _Replay:
    """``tickHeaderState`` then ``revalidateHeader`` for one ImmutableDB header.

    ``hdr`` is the ImmutableDB's ``GetHeader`` (a ``CardanoDiskHeader``: disk
    tag, raw bytes, slot, block number, hash). The ledger view the HFC tick
    takes is the snapshot's ledger telescope (its era bounds) with no per-era
    view: Praos's tick only carries that view (Praos.hs:442-468) and its
    reupdate takes none (:506-538).
    """
    if hdr.disk_tag != _CONWAY_DISK_TAG:
        raise NonConwayHeaderInReplay(
            f"header at slot {hdr.slot} has disk tag {hdr.disk_tag}; the snapshot boot "
            f"replays Conway headers only (TPraos is M7.3.18)"
        )
    header = decode_full(_CONWAY_VERSION, "Header", decode_header, hdr.raw)
    slot = hdr.slot
    st = db.header_state
    ledger_view = hfp.HardForkLedgerView(db.transition, db.ledger_telescope)
    ticked = hfp.tick(consensus_cfg, ledger_view, slot, st.header_state_chain_dep)
    chain_dep = hfp.reupdate(consensus_cfg, (_CONWAY, protocol_header_view(header)), slot, ticked)
    new_tip = AnnTip(slot, hdr.block_no, OneEraTipInfo(int(_CONWAY), hdr.hash))
    transition = (
        TransitionUnknown(slot) if isinstance(db.transition, TransitionUnknown) else db.transition
    )
    return _Replay(
        HeaderState(new_tip, chain_dep), transition, db.ledger_telescope, db.replayed + 1
    )


# ---------------------------------------------------------------------------
# The boot
# ---------------------------------------------------------------------------


def boot_header_state(
    ledger_dir: Path,
    immutable_db: ImmutableDB[Any],
    consensus_cfg: hfp.HardForkConsensusConfig,
    ledger_cfg: HardForkLedgerConfig,
    *,
    on_invalid: Callable[[SnapshotSkipped], None] | None = None,
) -> SnapshotBoot:
    """``LedgerDB.initialize``'s ``HeaderState`` for a Mithril-restored database.

    ``ledger_dir`` is ``<db>/ledger``; the replay goal is the ImmutableDB tip
    (``tipToPoint``, ``tipIsEBB``), as ``openDBInternal`` passes it
    (Storage/ChainDB/Impl.hs:160-205). ``on_invalid`` sees each skipped
    snapshot; each is also logged (event ``mithril.snapshot.invalid``).

    Raises:
        NoUsableLedgerSnapshot: no snapshot is usable.
        StreamCorruptedError: the loaded snapshot's point is not in the
            ImmutableDB (``replayStartingWith``'s critical invariant violation).
        NonConwayHeaderInReplay: a header after the snapshot is not Conway's.
        OSError: a snapshot's ``state`` or ``tables`` file is missing or
            unreadable (Haskell's ``FsError`` from ``withFile``).
    """
    from vibe.cardano.storage.ledger_db.api import LedgerDbCfg

    errors: dict[DiskSnapshot, BaseException] = {}
    skipped: list[SnapshotSkipped] = []
    init = _HeaderReplayInit(ledger_dir, consensus_cfg, ledger_cfg, errors)

    def snap_tracer(ev: Any) -> None:
        if not isinstance(ev, InvalidSnapshot):
            return
        rec = SnapshotSkipped(ev.snapshot, ev.failure, errors.get(ev.snapshot))
        skipped.append(rec)
        logger.warning(
            "Ledger snapshot %s skipped: %s",
            _name(rec.snapshot),
            rec.reason(),
            extra={"event": "mithril.snapshot.invalid", "snapshot": _name(rec.snapshot)},
        )
        if on_invalid is not None:
            on_invalid(rec)

    fs = init._fs
    snap_manager: SnapshotManager[Any] = SnapshotManager(
        list_snapshots=lambda: default_list_snapshots(fs) if ledger_dir.is_dir() else [],
        delete_snapshot_if_temporary=lambda _ds: None,
        take_snapshot=lambda _suffix, _st: None,
    )
    tip = immutable_db.get_tip()
    goal = tip_to_point(tip)
    stream = stream_api_with(NextItem, BlockComponent.GET_HEADER, immutable_db)
    cfg = LedgerDbCfg(consensus_cfg.k, None, None)
    try:
        init_log, replay = initialize(
            lambda _ev: None,
            snap_tracer,
            cfg,
            stream,
            goal,
            isinstance(tip, Tip) and tip.is_ebb,
            init,
            snap_manager,
        )
    except NoUsableLedgerSnapshot:
        newest = next((s.error for s in skipped if s.error is not None), None)
        raise NoUsableLedgerSnapshot(tuple(skipped)) from newest
    assert init.loaded is not None
    ds, ext = init.loaded
    logger.info(
        "Ledger snapshot %s loaded; %d ImmutableDB header(s) re-applied after it",
        _name(ds),
        replay.replayed,
        extra={
            "event": "mithril.snapshot.loaded",
            "snapshot": _name(ds),
            "replayed": replay.replayed,
        },
    )
    window = consensus_cfg.per_era[_CONWAY].praos_randomness_stabilisation_window
    return SnapshotBoot(
        ds, ext, replay.header_state, replay.replayed, init_log, tuple(skipped), window
    )


# ---------------------------------------------------------------------------
# The legacy PraosState the live ChainDB runs (deleted by M7.6.9)
# ---------------------------------------------------------------------------


def legacy_praos_state_of(
    header_state: CardanoHeaderState,
    *,
    epoch_length: int,
    security_param: int,
    active_slot_coeff: float,
    randomness_stabilisation_window: int | None = None,
) -> Any:
    """The legacy ``consensus.praos_state.PraosState`` holding ``header_state``'s nonces.

    ``NeutralNonce`` is the legacy ``NEUTRAL`` (32 zero bytes, the identity of
    its ``_combine``). ``current_epoch`` is the legacy ``last_slot //
    epoch_length`` (0 at ``Origin``), so the legacy ``LedgerSeq.extend`` stays
    self-consistent; it is wrong wherever the HFC's epochs are not that
    arithmetic (preprod, BHFC-3). The previous epoch nonce, the last slot and
    the OCert counters have no legacy field and are dropped. The window is the
    Conway ``ceil(4k/f)`` unless given (``praosRandomnessStabilisationWindow``).

    No Haskell counterpart (the ChainDB holds the ``PraosState`` itself);
    deleted with the legacy ChainDB by M7.6.9.
    """
    from vibe.cardano.consensus.praos_state import NEUTRAL, PraosState

    cd = header_state.header_state_chain_dep
    if int(cd.era) != int(_CONWAY):
        raise NonConwayHeaderInReplay(f"the chain-dependent state is in era {int(cd.era)}")
    st = cd.current.current_state

    def raw(n: Any) -> bytes:
        return NEUTRAL if n.hash is None else n.hash

    last = st.praos_state_last_slot
    window = randomness_stabilisation_window
    if window is None:
        window = ceil(4 * security_param / active_slot_coeff)
    return PraosState(
        epoch_nonce=raw(st.praos_state_epoch_nonce),
        evolving_nonce=raw(st.praos_state_evolving_nonce),
        candidate_nonce=raw(st.praos_state_candidate_nonce),
        lab_nonce=raw(st.praos_state_lab_nonce),
        last_epoch_block_nonce=raw(st.praos_state_last_epoch_block_nonce),
        current_epoch=0 if isinstance(last, Origin) else last // epoch_length,
        epoch_length=epoch_length,
        security_param=security_param,
        active_slot_coeff=active_slot_coeff,
        randomness_stabilisation_window=window,
    )
