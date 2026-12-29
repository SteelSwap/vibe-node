"""Replay a Haskell-written chain of Praos headers through vibe's header protocol (m7.3.9b).

The evidence harness of plan part 3.9b (M7.3.9, VNODE-683): every header of a
chain, in order, is ticked and validated by vibe's hard fork protocol, the way
the ChainDB's header validation does it, and the resulting ``HeaderState`` is
compared with the one Haskell wrote in a ``db-analyser --store-ledger``
snapshot. Inputs are files a Haskell node or Haskell's tools wrote, so the
same harness takes the Conway devnet chain ``db-synthesizer`` forges
(tests/conformance/vectors/consensus/praos-header-replay/, frozen by
:mod:`vibe.tools.oracle.praos_header_replay_vectors`) and a preview ImmutableDB
with db-analyser snapshots of its last epochs (below; preprod is held off until
its ImmutableDB is available, VNODE-683).

Per header (``validateHeader`` of the ChainDB, HeaderValidation.hs:514-542,
without the envelope, which the harness only checks for linkage):

1. the ledger view for its slot: the Praos view (``ledgerViewForecastAt`` at the
   snapshot's tip, ``protocolLedgerView`` of the snapshot's state ticked within
   its epoch after it; :class:`EpochLedgerViews`) answered from the snapshot of
   the header's epoch, wrapped
   in the hard fork view with the snapshot telescope's past bounds and its
   ``mostRecentTransitionInfo`` (``protocolLedgerView`` of the hard fork
   block, HardFork/Combinator/Ledger.hs:448-473). Within an epoch the Praos
   view does not change (``nesPd`` and the protocol parameters move only at
   NEWEPOCH), so any snapshot of the epoch at or before the header answers it;
2. ``tickChainDepState`` of the hard fork protocol
   (:func:`vibe.cardano.consensus.hardfork.combinator.protocol.tick`:
   HardFork/Combinator/Protocol.hs:198-240, then Praos ``tickChainDepState``,
   Protocol/Praos.hs:442-468);
3. ``updateChainDepState`` (:func:`~vibe.cardano.consensus.hardfork.combinator.protocol.update`:
   Protocol.hs:319-370, then Praos ``updateChainDepState``, Praos.hs:470-497:
   ``validateKESSignature`` and ``validateVRFSignature``, then
   ``reupdateChainDepState``).

A header the protocol rejects ends the replay with its
``HardForkValidationErr`` (the chain after it cannot be valid).

Haskell's side: ``db-analyser --store-ledger slot``
(ouroboros-consensus-cardano unstable-cardano-tools
Cardano/Tools/DBAnalyser/Analysis.hs:431-500) writes the ``ExtLedgerState``
after the first block at or after ``slot``; its ``HeaderState`` is
``[WithOrigin AnnTip, ChainDepState]`` (HeaderValidation.hs:728-750), read
here as raw bytes and compared with vibe's encoding of the replayed state.

Public chains (VNODE-683). The preview run replays the Conway tail of a preview
ImmutableDB whose tip is slot 89,771,093 (epochs 1036-1038 whole and the head
of 1039; not from ``Origin``: the earlier Babbage-era ledger view needs the
pre-Conway governance-state decode and the Alonzo-era headers are TPraos,
M7.3.18). Its replay directory is not in the repository; the evidence is
(tests/conformance/vectors/consensus/praos-header-replay-preview/: summary.json,
Haskell's ``HeaderState`` at each snapshot, the oracle's views). To regenerate:

1. db-analyser 11.2.4 (``vibe-devnet-init:11.2.4``; ``docker run --rm
   --network none``) over a copy of the ImmutableDB, once from genesis and then
   chained, each run ``--analyse-from`` the previous run's snapshot (its own
   ``ledger/`` holding only that snapshot)::

       db-analyser --db DB --config config.json --in-mem [--analyse-from S] --store-ledger T

   for T = 89510400, 89596800, 89683200 (the first block of epochs 1036-1038),
   89735034, 89743744 (the slots of M7.3.3's preview ``PraosState`` fixtures),
   89769600 (epoch 1039) and 89771093 (the tip). Each writes
   ``ledger/<slot>_db-analyser`` at the first block at or after T.
2. ``python -m vibe.tools.oracle.praos_header_replay_vectors --assemble OUT
   --net preview --immutable DB/immutable --config-dir
   infra/preview-deploy/haskell-preview/config --chunks 20720 20780 --start
   <the 89510400 snapshot's name> SNAPSHOT...`` (chunks are 4,320 slots: the
   ones from the start's chunk to the tip's).
3. ``VIBE_LEDGER_ORACLE_IMAGE=<pinned image> python -m
   vibe.tools.oracle.praos_header_replay_vectors --freeze-live OUT --net
   preview``: replays, refuses to freeze unless every header validates and
   every ``HeaderState`` is equal, asks the oracle for every header's view.
4. ``VIBE_PREVIEW_HEADER_REPLAY=OUT pytest
   tests/conformance/consensus/test_praos_header_replay.py`` re-runs the
   replay against the frozen evidence.

The PV 11 preview tail (VNODE-683; after the van Rossem hard fork, header
majors 11 and 12) is two windows of a later preview ImmutableDB (tip slot
131,648,911), chained the same way from the node's own V2 snapshot at slot
129,202,559 (``--analyse-from 129202559``; each run's ``ledger/`` holds only
its start snapshot) to T = 129600000, 129686400, 129772800, 129859200
(epochs 1500-1503), 131241600 (epoch 1519), 131328000, 131414400, 131500800,
131587200 (epochs 1520-1523) and 131648911 (the tip):

* ``pv11-cut``: ``--chunks 30000 30060``, ``--start`` the 129600000 snapshot,
  the four snapshots of epochs 1500-1503. A header sits exactly on epoch
  1500's candidate-nonce cut-off slot (129,651,840).
* ``pv11-tip``: ``--chunks 30400 30474``, ``--start`` the 131328000 snapshot,
  the five snapshots of epochs 1520-1523 and the tip.

Each is frozen with ``--freeze-live OUT --net preview --out
tests/conformance/vectors/consensus/praos-header-replay-preview-pv11-<window>``
and re-run with ``VIBE_PREVIEW_PV11_CUT_HEADER_REPLAY`` /
``VIBE_PREVIEW_PV11_TIP_HEADER_REPLAY``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, decode_full_decoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.forecast import ledger_view_forecast_at, protocol_ledger_view
from vibe.cardano.consensus.hardfork.cardano.eras import (
    CardanoEra,
    era_index_of_block_tag,
    era_name,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator import protocol as hfc
from vibe.cardano.consensus.hardfork.combinator.block import OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkState,
    most_recent_transition_info,
)
from vibe.cardano.consensus.header_validation import AnnTip, HeaderState
from vibe.cardano.consensus.ledger.snapshot import (
    CardanoExtLedgerState,
    decode_ext_ledger_state,
    encode_header_state,
)
from vibe.cardano.consensus.protocol.praos import HeaderView, PraosLedgerView
from vibe.cardano.consensus.shelley.block import protocol_header_view
from vibe.cardano.network.block import GenesisHash
from vibe.cardano.protocol.praos.header import Header, decode_header
from vibe.cardano.storage.cardano_disk import cbor_item_end, decode_cardano_disk_block

__all__ = [
    "ChainHeader",
    "EpochLedgerViews",
    "ReplayInputs",
    "ReplayResult",
    "Snapshot",
    "encode_replayed_header_state",
    "header_state_bytes",
    "load_replay_dir",
    "load_snapshot",
    "read_chunk_headers",
    "replay_headers",
    "run_replay",
    "slot_epoch",
]


# ---------------------------------------------------------------------------
# Headers out of ImmutableDB chunk files
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainHeader:
    """One header of the chain, as the ImmutableDB holds it.

    Attributes:
        era: the block's era (``CardanoEras`` index of ``era_index_of_block_tag``).
        slot, block_no, hash: the header's fields; ``hash`` is Blake2b-256 of ``raw``.
        prev_hash: ``None`` for ``GenesisHash``.
        raw: the header's original bytes.
        header: vibe's decode of ``raw`` at the era's ``eraProtVerLow``.
    """

    era: CardanoEra
    slot: int
    block_no: int
    hash: bytes
    prev_hash: bytes | None
    raw: bytes
    header: Header

    def view(self) -> HeaderView:
        """``validateView``: ``protocolHeaderView`` of the Praos header (ShelleyHFC, PP:123-133)."""
        return protocol_header_view(self.header)


def read_chunk_headers(chunks: Iterable[Path]) -> list[ChainHeader]:
    """Every block header in ImmutableDB chunk files, in file then offset order.

    A chunk file is the blocks' disk encodings back to back
    (``encodeDiskHfcBlock``, ouroboros-consensus-cardano Cardano/Node.hs:159-180:
    ``[era_tag, block]``); each is split with :func:`cbor_item_end` and read
    with the ImmutableDB's codec (``decodeDiskHfcBlock``, N:181-207). Only
    Praos eras (Babbage, Conway) are kept: earlier blocks carry no Praos header
    (a preview chain from genesis starts with Byron's epoch boundary block).
    """
    out: list[ChainHeader] = []
    for chunk in chunks:
        data = Path(chunk).read_bytes()
        at = 0
        while at < len(data):
            end = cbor_item_end(data, at)
            blk = decode_cardano_disk_block(data[at:end])
            at = end
            era, _ebb = era_index_of_block_tag(blk.header.disk_tag)
            name = era_name(era)
            if name not in ("Babbage", "Conway"):
                continue
            hdr = blk.header
            header = decode_full_decoder(ERA_PROT_VER_LOW[name], "Header", decode_header, hdr.raw)
            prev = hdr.prev_hash
            out.append(
                ChainHeader(
                    era=era_of_index(era),
                    slot=hdr.slot,
                    block_no=hdr.block_no,
                    hash=bytes(hdr.hash),
                    prev_hash=None if isinstance(prev, GenesisHash) else bytes(prev.hash),
                    raw=bytes(hdr.raw),
                    header=header,
                )
            )
    return out


# ---------------------------------------------------------------------------
# db-analyser snapshots
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A ``db-analyser --store-ledger`` snapshot: its ``state`` file, decoded.

    Attributes:
        name: the snapshot directory's name (``<slot>_db-analyser``).
        data: the ``state`` file's bytes.
        ext: vibe's decode of it (``decode_ext_ledger_state``, plan module 3.14a).
    """

    name: str
    data: bytes
    ext: CardanoExtLedgerState

    @property
    def tip_slot(self) -> int:
        tip = self.ext.header_state.header_state_tip
        return int(tip.ann_tip_slot_no)


def load_snapshot(path: Path) -> Snapshot:
    """Read ``path/state`` (a snapshot directory) or ``path`` (a ``state`` file)."""
    path = Path(path)
    state = path / "state" if path.is_dir() else path
    data = state.read_bytes()
    name = state.parent.name if state.name == "state" else state.name
    return Snapshot(name, data, decode_ext_ledger_state(data))


def header_state_bytes(state_file: bytes) -> bytes:
    """The ``HeaderState`` of a snapshot ``state`` file, as Haskell wrote it.

    ``encodeL`` = ``[1, ExtLedgerState]`` (Storage/LedgerDB/Snapshots.hs:465-469)
    and ``ExtLedgerState`` = ``[ledgerState, headerState, perasState]``
    (Ledger/Extended.hs:411-438); a 2-element ``ExtLedgerState`` (no Peras
    state) is read too. Only byte slicing: nothing is decoded into vibe types.
    """
    r = CborReader(state_file)
    if r.decode_list_len() != 2 or r.decode_word() != 1:
        raise ValueError("not a version-1 snapshot state file")
    if r.decode_list_len() not in (2, 3):
        raise ValueError("ExtLedgerState is not a 2- or 3-list")
    r.skip_term()  # the ledger state telescope
    start = r.offset()
    r.skip_term()
    return bytes(state_file[start : r.offset()])


# ---------------------------------------------------------------------------
# Ledger views, one snapshot per epoch
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _EpochSource:
    """A snapshot's current-era ``ShelleyLedgerConfig``, state and epoch arithmetic."""

    cfg: Any
    state: Any
    era_start_slot: int
    era_start_epoch: int
    epoch_size: int

    def epoch_of(self, slot: int) -> int:
        """``slotToEpoch`` of the current era's ``EraParams``, no later era known
        (HardFork/History/Qry.hs).
        """
        return self.era_start_epoch + (slot - self.era_start_slot) // self.epoch_size

    def praos_view(self, slot: int) -> PraosLedgerView:
        """The snapshot's Praos view for a ``slot`` of its epoch, at or after its tip.

        At the tip it is ``forecastFor (ledgerViewForecastAt cfg st) slot``;
        after it, ``protocolLedgerView`` of the state ticked within its epoch
        (Shelley/Ledger/SupportsProtocol.hs:79-127): TICKF changes nothing
        inside an epoch, and the harness has one snapshot per epoch, so it does
        not stop at the forecast range ``3k/f`` slots after the tip as the
        forge's view does.
        """
        from vibe.cardano.consensus.shelley.ledger import TickedShelleyLedgerState
        from vibe.cardano.network.block import Origin

        st = self.state
        forecast = ledger_view_forecast_at(self.cfg, st)
        at = forecast.forecast_at
        if not isinstance(at, Origin):
            if slot == at:
                return forecast.forecast_for(slot)  # type: ignore[no-any-return]
            if slot < at:
                raise LookupError(f"slot {slot} is before the snapshot's tip at {at}")
        ticked = TickedShelleyLedgerState(
            st.shelley_ledger_tip, st.shelley_ledger_transition, st.shelley_ledger_state
        )
        return protocol_ledger_view(self.cfg, ticked)  # type: ignore[no-any-return]


class EpochLedgerViews:
    """The hard fork ledger view of a slot, from the snapshot of the slot's epoch.

    For ``slot`` the snapshot used is the latest one whose tip is at or before
    ``slot`` and in the same epoch; its Praos view is ``forecastFor`` of
    ``ledgerViewForecastAt`` (the current forecast) at the tip and
    ``protocolLedgerView`` of the state ticked within its epoch after it
    (:class:`_EpochSource`). No snapshot for the epoch is a harness input error
    (``LookupError``), not a verdict.
    """

    def __init__(self, ledger_cfg: Any, snapshots: Sequence[Snapshot]) -> None:
        self._cfg = ledger_cfg
        entries = []
        for snap in sorted(snapshots, key=lambda s: s.tip_slot):
            hfs = snap.ext.ledger_state
            era = hfs.era
            src = _EpochSource(
                cfg=ledger_cfg.per_era[era].shelley_ledger_config,
                state=hfs.current.current_state,
                era_start_slot=hfs.current.current_start.bound_slot,
                era_start_epoch=hfs.current.current_start.bound_epoch,
                epoch_size=ledger_cfg.shape.eras[era].era_epoch_size,
            )
            entries.append((snap, src))
        self._entries = entries
        self.used: dict[str, list[int]] = {}

    def snapshot_for(self, slot: int) -> tuple[Snapshot, _EpochSource]:
        best = None
        for snap, src in self._entries:
            if snap.tip_slot <= slot and src.epoch_of(snap.tip_slot) == src.epoch_of(slot):
                best = (snap, src)
        if best is None:
            raise LookupError(f"no snapshot of the epoch of slot {slot} at or before it")
        return best

    def praos_view(self, slot: int) -> PraosLedgerView:
        """The Praos ledger view for ``slot``, from the snapshot of its epoch."""
        snap, src = self.snapshot_for(slot)
        self.used.setdefault(snap.name, []).append(slot)
        return src.praos_view(slot)

    def at(self, slot: int) -> hfc.HardForkLedgerView:
        """``protocolLedgerView`` of the hard fork block for ``slot``.

        The telescope keeps the snapshot's past bounds; its current state is
        the Praos view; the transition is ``mostRecentTransitionInfo`` of the
        snapshot's ledger telescope (within an era and an epoch the ticked
        state's is the same: HardFork/Combinator/Ledger.hs:168-209).
        """
        snap, _src = self.snapshot_for(slot)
        hfs = snap.ext.ledger_state
        view = self.praos_view(slot)
        return hfc.HardForkLedgerView(
            most_recent_transition_info(self._cfg, hfs),
            HardForkState(hfs.past, Current(hfs.current.current_start, view)),
        )


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ReplayResult:
    """What the replay did.

    Attributes:
        validated: the headers ``updateChainDepState`` accepted.
        rejected: the header the protocol rejected and its error, or ``None``.
        state: the ``HeaderState`` after the last accepted header.
        checkpoints: the ``HeaderState`` after the header at each requested slot.
    """

    validated: int = 0
    rejected: tuple[ChainHeader, hfc.HardForkValidationErr] | None = None
    state: HeaderState[Any] | None = None
    checkpoints: dict[int, HeaderState[Any]] = field(default_factory=dict)


def _ann_tip(h: ChainHeader) -> AnnTip[OneEraTipInfo]:
    """``getAnnTip`` of the hard fork header: slot, block number, ``OneEraTipInfo`` hash."""
    return AnnTip(h.slot, h.block_no, OneEraTipInfo(h.era, h.hash))


def replay_headers(
    consensus_cfg: hfc.HardForkConsensusConfig,
    views: Any,
    start: HeaderState[Any],
    headers: Sequence[ChainHeader],
    *,
    checkpoint_slots: Iterable[int] = (),
    view_of: Callable[[ChainHeader], HeaderView] = ChainHeader.view,
) -> ReplayResult:
    """Tick and validate every header from ``start``; stop at the first rejection.

    ``views.at(slot)`` gives the hard fork ledger view (:class:`EpochLedgerViews`).
    The headers must chain (block number +1, previous hash = the tip's hash, or
    ``GenesisHash`` and block 0 from ``Origin``); a gap is a ``ValueError``, an
    input error, not a verdict. ``view_of`` gives a header's validate view
    (``ChainHeader.view``; the mutation tests pass an edited one).

    Haskell: per header ``tickHeaderState`` then ``validateHeader``'s
    ``updateChainDepState`` (HeaderValidation.hs:232-244, 514-542) of the hard
    fork protocol.
    """
    wanted = set(checkpoint_slots)
    res = ReplayResult(state=start)
    state = start.header_state_chain_dep
    tip = start.header_state_tip
    for h in headers:
        if isinstance(tip, AnnTip):
            ok = h.prev_hash == tip.ann_tip_info.tip_info_hash() and (
                h.block_no == tip.ann_tip_block_no + 1
            )
        else:
            ok = h.prev_hash is None and h.block_no == 0
        if not ok:
            raise ValueError(f"header at slot {h.slot} does not extend the tip {tip!r}")
        ticked = hfc.tick(consensus_cfg, views.at(h.slot), h.slot, state)
        try:
            state = hfc.update(consensus_cfg, (h.era, view_of(h)), h.slot, ticked)
        except hfc.HardForkValidationErr as e:
            res.rejected = (h, e)
            return res
        tip = _ann_tip(h)
        res.validated += 1
        res.state = HeaderState(tip, state)
        if h.slot in wanted:
            res.checkpoints[h.slot] = res.state
    return res


def encode_replayed_header_state(state: HeaderState[Any]) -> bytes:
    """``encodeHeaderState`` with the disk codecs (HeaderValidation.hs:728-740), to compare
    with :func:`header_state_bytes`.
    """
    return encode_header_state(state)


# ---------------------------------------------------------------------------
# A replay directory
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReplayInputs:
    """Everything a replay reads, loaded from a replay directory.

    Layout (the frozen devnet chain, and the preview/preprod data of VNODE-683)::

        chain.json           {"start": "origin" | "<snapshot name>", "snapshots": [...], ...}
        env/configuration.yaml and the genesis files it names
        immutable/*.chunk    ImmutableDB chunk files (or one blocks.chunk)
        snapshot/<name>/state  db-analyser --store-ledger output

    ``start`` ``origin`` replays from ``pInfoInitLedger``'s ``HeaderState``
    (``protocolInfoCardano``, plan module 3.16): the chain must start at
    genesis. A snapshot name starts from that snapshot's ``HeaderState`` and
    replays the headers after its tip, as a run over the last epochs of a long
    chain does.

    Attributes:
        cfg: the Cardano ``TopLevelConfig``.
        start: the ``HeaderState`` the replay starts from.
        headers: the headers to replay, in chain order.
        snapshots: every snapshot, by tip slot.
        final: the snapshot whose ``HeaderState`` the replay must end equal to.
        meta: ``chain.json``.
    """

    cfg: Any
    start: HeaderState[Any]
    headers: list[ChainHeader]
    snapshots: list[Snapshot]
    final: Snapshot
    meta: dict[str, Any]


def load_replay_dir(root: Path) -> ReplayInputs:
    """Read a replay directory (:class:`ReplayInputs`)."""
    from vibe.cardano.consensus.hardfork.cardano.node import (
        cardano_top_level_config,
        protocol_info_cardano,
    )
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        protocol_params_from_files,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    root = Path(root)
    meta = json.loads((root / "chain.json").read_text())
    nc = build_node_configuration(["run", "--config", str(root / "env/configuration.yaml")])
    params = protocol_params_from_files(
        nc.protocol_config, read_genesis_files(nc.protocol_config, nc.protocol_files)
    )
    snapshots = sorted(
        (load_snapshot(root / "snapshot" / s["snapshot"]) for s in meta["snapshots"]),
        key=lambda s: s.tip_slot,
    )
    by_name = {s.name: s for s in snapshots}
    final = by_name[next(s["snapshot"] for s in meta["snapshots"] if s.get("role") == "final")]
    chunks = sorted((root / "immutable").glob("*.chunk")) or [root / "blocks.chunk"]
    headers = read_chunk_headers(chunks)
    if meta.get("start", "origin") == "origin":
        genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
        pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
        cfg, start = pinfo.pinfo_config, pinfo.pinfo_init_ledger.header_state
    else:
        cfg = cardano_top_level_config(params)
        first = by_name[meta["start"]]
        start = first.ext.header_state
        headers = [h for h in headers if h.slot > first.tip_slot]
    headers = [h for h in headers if h.slot <= final.tip_slot]
    return ReplayInputs(cfg, start, headers, snapshots, final, meta)


def run_replay(inputs: ReplayInputs) -> tuple[ReplayResult, EpochLedgerViews]:
    """Replay ``inputs`` with the per-epoch ledger views of its snapshots."""
    views = EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
    res = replay_headers(
        inputs.cfg.protocol,
        views,
        inputs.start,
        inputs.headers,
        checkpoint_slots=[s.tip_slot for s in inputs.snapshots],
    )
    return res, views


def slot_epoch(inputs: ReplayInputs, slot: int) -> int:
    """The epoch of ``slot`` in the final snapshot's current era.

    ``slotToEpoch`` of that era's ``EraSummary`` (HardFork/History/Qry.hs): its
    start ``Bound`` and its ``EraParams`` epoch size, as
    :meth:`_EpochSource.epoch_of`. Not ``slot // epochLength``: a chain whose Byron epochs have
    another length (preprod's four 21,600-slot epochs) puts every later epoch
    boundary elsewhere. Valid for slots of that era and of earlier eras with
    the same epoch size starting on an epoch boundary of it.
    """
    hfs = inputs.final.ext.ledger_state
    start = hfs.current.current_start
    size = inputs.cfg.ledger.shape.eras[hfs.era].era_epoch_size
    return start.bound_epoch + (slot - start.bound_slot) // size
