"""Block differential harness (plan module m7.0.11, part a; VNODE-560).

The same block sequence goes to the Haskell ledger oracle and to vibe, and
the two verdicts are compared block by block. This module holds the pieces
both sides share; ``vibe.tools.oracle.block_vectors`` records the Haskell
side with the pinned oracle image, and
``tests/conformance/differential/block/`` compares vibe with the frozen
Haskell verdicts offline.

* **The chain.** A Haskell-format ImmutableDB (``immutable/``) read with the
  secondary index layout of ouroboros-consensus 5.5.0.0
  (``Storage/ImmutableDB/Impl/Index/Secondary.hs:97-136``: per block
  ``blockOffset`` Word64, ``headerOffset`` Word16, ``headerSize`` Word16,
  ``checksum`` CRC32, the 32-byte header hash, ``blockOrEBB`` Word64, all
  big-endian). Every block is checked against its CRC and its header hash,
  so a frozen fixture that changed is refused before any verdict is read.
* **Cases** (:class:`BlockCase`). Each case is a block applied to the
  ledger state after a named parent block: the chain's own blocks (validate
  and reapply), and blocks made from them by the byte-level mutations in
  :data:`MUTATIONS` (a flipped KES signature, an indefinite-length body, a
  foreign body), a block applied on top of itself (a duplicate) and a block
  whose parent is missing (an orphan). The Haskell verdict of each is the
  ledger oracle's ``apply_block`` (``tickThenApply``/``tickThenReapply`` of
  the LedgerDB forker, ``Storage/LedgerDB/Forker.hs:424-457``).
* **Verdicts.** ``ExtValidationError`` has ``Show`` but no CBOR codec in
  11.2.4 (``Ledger/Extended.hs:94-115``), so a rejection is compared by its
  constructor path (:attr:`HaskellVerdict.err_path`), not by bytes.
* **vibe sinks.** :class:`vibe.tools.oracle.types.VibeChainSink` is vibe's
  block entry point (``ChainDB.addBlockAsync`` plus tip and digests);
  :class:`VibeLedgerSink` is the ledger-level one (``tickThenApply`` on an
  ``ExtLedgerState``). :class:`LegacyChainDBSink` adapts today's ChainDB
  (``vibe.cardano.storage.chaindb``), :class:`ChainSelSink` the ported
  ChainSel over the V2 LedgerDB and the VolatileDB (the C2 cutover's chain
  sink, plan module 6.9), :class:`LibraryExtLedgerSink` today's extended
  ledger (``vibe.cardano.consensus.ledger.extended``). None may be called
  from the live path; they are test adapters.

Chain-level expectations (:func:`chain_scenario`) are derived from the
ledger verdicts only where ChainDB's answer follows from them: a block that
extends the selected chain is adopted exactly when ``apply_block`` accepts
it on the tip's state (``chainSelectionForBlock`` then ``validateCandidate``,
``Storage/ChainDB/Impl/ChainSel.hs:618-632,1292-1345``), and a block already
on the chain changes nothing (``olderThanImmTip``/``isMember`` checks,
ChainSel.hs:488-506). A mutated block that keeps the valid block's hash (the
body mutations) is left out of chain scenarios: Haskell remembers invalid
blocks by hash (``cdbInvalid``), so its effect on the valid block needs the
ChainDB session ops of part b.
"""

from __future__ import annotations

import hashlib
import json
import struct
import tempfile
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

__all__ = [
    "KES_SIGNATURE_SIZE",
    "MUTATIONS",
    "SECONDARY_ENTRY",
    "BlockCase",
    "ChainBlock",
    "ChainSelSink",
    "ChainStep",
    "HaskellVerdict",
    "LegacyChainDBSink",
    "LibraryExtLedgerSink",
    "VibeLedgerSink",
    "VibeVerdict",
    "body_indefinite",
    "chain_scenario",
    "compare_verdicts",
    "foreign_body",
    "kes_flip",
    "load_cases",
    "read_immutable",
    "vibe_err_path",
]

SECONDARY_ENTRY = struct.Struct(">QHHI32sQ")
"""One secondary index entry (``putEntry``, Index/Secondary.hs:124-136)."""

KES_SIGNATURE_SIZE = 448
"""``SigKES (Sum6KES Ed25519DSIGN Blake2b_256)``: the last field of a Praos header."""

Mode = Literal["validate", "reapply"]


@dataclass(frozen=True, slots=True)
class ChainBlock:
    """One block of a Haskell-format ImmutableDB chunk.

    ``raw`` is the disk encoding (``[era, block]``, the bytes the chunk holds);
    ``header_offset``/``header_size`` locate the header in it (the secondary
    index's ``headerOffset``/``headerSize``, ``getHfcBinaryBlockInfo``).
    """

    index: int
    chunk: int
    slot: int
    hash: bytes
    header_offset: int
    header_size: int
    raw: bytes

    @property
    def header(self) -> bytes:
        """The header's bytes inside :attr:`raw`."""
        return self.raw[self.header_offset : self.header_offset + self.header_size]

    @property
    def body(self) -> bytes:
        """Everything after the header: the era block's body fields."""
        return self.raw[self.header_offset + self.header_size :]


def read_immutable(directory: Path) -> list[ChainBlock]:
    """Every block of the ImmutableDB in ``directory``, in chain order.

    Each block's bytes run from its entry's ``blockOffset`` to the next
    entry's (or the chunk's end: ``readEntry``'s ``LastEntry``,
    Index/Secondary.hs:196-230). Raises ``ValueError`` if a block's CRC32 or
    header hash (Blake2b-256 of the header bytes) is not the one the index
    records, or an entry is an EBB (no era after Byron has one).
    """
    blocks: list[ChainBlock] = []
    for sec in sorted(directory.glob("*.secondary")):
        chunk_no = int(sec.stem)
        index = sec.read_bytes()
        chunk = (directory / f"{sec.stem}.chunk").read_bytes()
        if len(index) % SECONDARY_ENTRY.size:
            raise ValueError(f"{sec.name}: {len(index)} bytes is not a whole number of entries")
        entries = [
            SECONDARY_ENTRY.unpack_from(index, i)
            for i in range(0, len(index), SECONDARY_ENTRY.size)
        ]
        for j, (off, h_off, h_size, crc, h_hash, slot) in enumerate(entries):
            end = entries[j + 1][0] if j + 1 < len(entries) else len(chunk)
            raw = chunk[off:end]
            if zlib.crc32(raw) != crc:
                raise ValueError(f"{sec.stem}.chunk entry {j}: CRC mismatch")
            header = raw[h_off : h_off + h_size]
            if hashlib.blake2b(header, digest_size=32).digest() != h_hash:
                raise ValueError(f"{sec.stem}.chunk entry {j}: header hash mismatch")
            blocks.append(ChainBlock(len(blocks), chunk_no, slot, h_hash, h_off, h_size, raw))
    return blocks


# ---------------------------------------------------------------------------
# Mutations (byte level; the Haskell verdict of each result is recorded)
# ---------------------------------------------------------------------------


def kes_flip(b: ChainBlock, byte: int = 0) -> bytes:
    """``b`` with one bit of its KES signature flipped (the header's last 448 bytes).

    The header stays well-formed CBOR (``bytes .size 448``), so it decodes and
    the signature check (``validateKESSignature``, Praos.hs) rejects it.
    """
    end = b.header_offset + b.header_size
    start = end - KES_SIGNATURE_SIZE
    if b.raw[start - 3 : start] != b"\x59\x01\xc0":
        raise ValueError(f"block {b.index}: no 448-byte KES signature at the header's end")
    out = bytearray(b.raw)
    out[start + byte] ^= 0x01
    return bytes(out)


def body_indefinite(b: ChainBlock) -> bytes:
    """``b`` with its empty transaction-body list written indefinite-length (``9f ff``).

    The same value in one more byte: the body's size and hash no longer match
    the header (BBODY's ``WrongBlockBodySizeBBODY`` and ``InvalidBodyHashBBODY``,
    cardano-ledger Shelley/Rules/Bbody.hs:251-294), while the header and its
    signature are untouched. Only for a block whose transaction list is empty.
    """
    body = b.body
    if not body.startswith(b"\x80"):
        raise ValueError(f"block {b.index}: transaction bodies are not an empty definite list")
    return b.raw[: b.header_offset + b.header_size] + b"\x9f\xff" + body[1:]


def foreign_body(b: ChainBlock, body: bytes) -> bytes:
    """``b``'s header (and era tag) with another block's body fields after it.

    A swapped body: the header names a different body hash and size.
    """
    return b.raw[: b.header_offset + b.header_size] + body


MUTATIONS: Mapping[str, Callable[..., bytes]] = {
    "kes_flip": kes_flip,
    "body_indefinite": body_indefinite,
    "foreign_body": foreign_body,
}
"""The byte-level mutations, by case kind."""


# ---------------------------------------------------------------------------
# Cases and verdicts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HaskellVerdict:
    """The ledger oracle's ``apply_block`` answer for one case.

    ``digests`` holds SHA-256 of each digest field (``ext_ledger_state``,
    ``utxo``, ``gov_state``, ``pparams``, ``pool_distr``, ``praos_state``) for
    an accepted block, empty otherwise.
    """

    accepted: bool
    stage: str | None = None
    err_path: tuple[str, ...] = ()
    err_text: str | None = None
    tip_slot: int | None = None
    tip_hash: str | None = None
    block_no: int | None = None
    digests: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BlockCase:
    """One block applied to the ledger state after ``parent`` (a chain index).

    ``kind`` is ``valid``, ``duplicate`` (the parent block itself), ``orphan``
    (the block after ``block``, so its parent is missing) or a key of
    :data:`MUTATIONS`. ``block_sha256`` pins the bytes the case is made of.
    """

    case_id: str
    kind: str
    block: int
    parent: int
    mode: Mode
    block_sha256: str
    haskell: HaskellVerdict

    def block_bytes(self, chain: Sequence[ChainBlock], foreign: bytes | None = None) -> bytes:
        """Rebuild the case's block from the chain (and the foreign body)."""
        b = chain[self.block]
        if self.kind in ("valid", "duplicate", "orphan"):
            raw = b.raw
        elif self.kind == "foreign_body":
            if foreign is None:
                raise ValueError("foreign_body needs the foreign body bytes")
            raw = foreign_body(b, foreign)
        else:
            raw = MUTATIONS[self.kind](b)
        if hashlib.sha256(raw).hexdigest() != self.block_sha256:
            raise ValueError(f"{self.case_id}: rebuilt block does not match its recorded SHA-256")
        return raw

    def to_json(self) -> dict[str, Any]:
        """The frozen line (``verdicts.jsonl``)."""
        h = self.haskell
        return {
            "case": self.case_id,
            "kind": self.kind,
            "block": self.block,
            "parent": self.parent,
            "mode": self.mode,
            "block_sha256": self.block_sha256,
            "accepted": h.accepted,
            "stage": h.stage,
            "err_path": list(h.err_path),
            "err_text": h.err_text,
            "tip_slot": h.tip_slot,
            "tip_hash": h.tip_hash,
            "block_no": h.block_no,
            "digests": dict(h.digests),
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> BlockCase:
        """Parse one frozen line."""
        return cls(
            case_id=d["case"],
            kind=d["kind"],
            block=d["block"],
            parent=d["parent"],
            mode=d["mode"],
            block_sha256=d["block_sha256"],
            haskell=HaskellVerdict(
                accepted=d["accepted"],
                stage=d.get("stage"),
                err_path=tuple(d.get("err_path") or ()),
                err_text=d.get("err_text"),
                tip_slot=d.get("tip_slot"),
                tip_hash=d.get("tip_hash"),
                block_no=d.get("block_no"),
                digests=d.get("digests") or {},
            ),
        )


def load_cases(path: Path) -> list[BlockCase]:
    """The frozen cases of a ``verdicts.jsonl``."""
    return [
        BlockCase.from_json(json.loads(line)) for line in path.read_text().splitlines() if line
    ]


@dataclass(frozen=True, slots=True)
class VibeVerdict:
    """vibe's answer for one case: accepted or not, and the error's constructor path."""

    accepted: bool
    err_path: tuple[str, ...] = ()
    err_text: str | None = None
    state: Any = None


def vibe_err_path(exc: BaseException) -> tuple[str, ...]:
    """The constructor path of a vibe ``ExtValidationError`` in Haskell's names.

    vibe's exception classes carry the Haskell constructor names
    (``ExtValidationErrorLedger``, ``ExtValidationErrorHeader``, ...) and
    hold the wrapped error in ``error`` (or ``args[0]``). The path is the
    class names down that chain, which is what :func:`compare_verdicts`
    compares with the oracle's path at the depth both share. An error from one
    era of the hard fork (``HardForkLedgerErrorFromEra``,
    ``HardForkValidationErrFromEra``) carries its era in ``era``; the oracle
    names the ``NS`` index there with the era's lower-case name
    (``eraNames``, infra/ledger-oracle/src/LedgerOracle/Ledger.hs:954-958), so
    the path has that name after the constructor.
    """
    path: list[str] = []
    cur: Any = exc
    while isinstance(cur, BaseException) and len(path) < 8:
        name = type(cur).__name__
        path.append(_VIBE_NAMES.get(name, name))
        era = getattr(cur, "era", None)
        if isinstance(era, int) and 0 <= era < len(_ORACLE_ERA_NAMES):
            path.append(_ORACLE_ERA_NAMES[era])
        inner = getattr(cur, "error", None)
        if inner is None and cur.args:
            inner = cur.args[0]
        cur = inner
    return tuple(path)


_ORACLE_ERA_NAMES = (
    "byron",
    "shelley",
    "allegra",
    "mary",
    "alonzo",
    "babbage",
    "conway",
    "dijkstra",
)
"""The oracle's era names by ``NS`` index (``eraNames``, LedgerOracle/Ledger.hs:954-955)."""

_VIBE_NAMES: Mapping[str, str] = {
    # vibe's class for the ``HeaderEnvelopeError`` constructor of
    # ``HeaderError`` (HeaderValidation.hs:452); its own ``HeaderEnvelopeError``
    # is the envelope error type.
    "HeaderEnvelopeFailure": "HeaderEnvelopeError",
}


def compare_verdicts(h: HaskellVerdict, v: VibeVerdict, *, depth: int = 2) -> str | None:
    """``None`` when vibe agrees with Haskell, else what differs.

    Agreement is the same verdict and, for a rejection, the same first
    ``depth`` constructors of the error path (``2``: which of
    ``ExtValidationErrorLedger``/``ExtValidationErrorHeader`` and the layer
    below it, ``HardForkLedgerErrorFromEra``, ``HeaderProtocolError`` or
    ``HeaderEnvelopeError``). The era-level names are compared once the
    modules that port them deepen ``depth``.
    """
    if h.accepted != v.accepted:
        return f"Haskell {'accepts' if h.accepted else 'rejects'}, vibe {'accepts' if v.accepted else 'rejects'}"
    if not h.accepted and h.err_path[:depth] != v.err_path[:depth]:
        return f"error class differs: Haskell {h.err_path[:depth]}, vibe {v.err_path[:depth]}"
    return None


# ---------------------------------------------------------------------------
# Chain-level scenarios
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainStep:
    """One block given to a chain sink and the tip Haskell's ChainDB then has."""

    label: str
    raw: bytes
    tip_slot: int
    tip_hash: bytes
    tip_block_no: int


def chain_scenario(
    chain: Sequence[ChainBlock],
    cases: Sequence[BlockCase],
    *,
    upto: int | None = None,
    kinds: Sequence[str] = ("kes_flip", "duplicate"),
) -> Iterator[ChainStep]:
    """The chain from its first block, with each ``kinds`` case given just before its block.

    The expected tip after every step follows from the ledger verdicts (see
    the module docstring): the chain's own block ``i`` makes block ``i`` the
    tip; a rejected extension of the tip (``kes_flip``: a header of its own
    hash) and a block already on the chain (``duplicate``) leave the tip
    where it was. Other kinds are refused here.
    """
    allowed = {"kes_flip", "duplicate"}
    if not set(kinds) <= allowed:
        raise ValueError(
            f"chain scenarios take only {sorted(allowed)}, not {sorted(set(kinds) - allowed)}"
        )
    by_block: dict[int, list[BlockCase]] = {}
    for c in cases:
        if c.kind in kinds and c.mode == "validate":
            # A duplicate's block is the parent (the tip); file it under the
            # next block so it is given while that parent is still the tip.
            key = c.block + 1 if c.kind == "duplicate" else c.block
            by_block.setdefault(key, []).append(c)
    last = len(chain) - 1 if upto is None else upto
    first = chain[0]
    yield ChainStep(f"block {first.index}", first.raw, first.slot, first.hash, 0)
    tip = first
    tip_no = 0
    for b in chain[1 : last + 1]:
        for c in by_block.get(b.index, ()):
            if c.haskell.accepted:
                raise ValueError(f"{c.case_id}: Haskell accepts it; not a tip-preserving step")
            yield ChainStep(c.case_id, c.block_bytes(chain), tip.slot, tip.hash, tip_no)
        tip, tip_no = b, tip_no + 1
        yield ChainStep(f"block {b.index}", b.raw, b.slot, b.hash, tip_no)


# ---------------------------------------------------------------------------
# vibe sinks over today's code (test adapters; never on the live path)
# ---------------------------------------------------------------------------


@runtime_checkable
class VibeLedgerSink(Protocol):
    """vibe's ledger-level block application: ``tickThenApply`` on an ``ExtLedgerState``."""

    def load(self, snapshot: Path) -> Any:
        """Read a v1 ledger snapshot directory; returns vibe's state."""
        ...

    def apply(self, state: Any, block: bytes, mode: Mode) -> VibeVerdict:
        """Apply a disk-encoded block to ``state``; the verdict and, if accepted, the new state."""
        ...


class LegacyChainDBSink:
    """:class:`~vibe.tools.oracle.types.VibeChainSink` over the pre-cutover ChainDB.

    Today's ``vibe.cardano.storage.chaindb.ChainDB`` with a disk ImmutableDB,
    a VolatileDB and a LedgerDB in a temporary directory, its chain-selection
    runner started, and ``add_block`` given what a fetched block carries
    (decoded with vibe's ``decode_cardano_disk_block``). It validates no
    header and no body (EVID-MISS-1, owned by m7.6.9), so it agrees with
    Haskell on valid chains and duplicates and adopts every invalid
    extension. ``digests`` is not available: the legacy path holds no
    ``ExtLedgerState`` (m7.6.3b, m7.6.8).

    Haskell: ``addBlockAsync`` then ``blockProcessed`` (ChainDB/API.hs:180-204,
    590-591), ``getTipPoint``.
    """

    def __init__(self, k: int = 5) -> None:
        from vibe.cardano.storage.chaindb import ChainDB
        from vibe.cardano.storage.immutable import ImmutableDB
        from vibe.cardano.storage.ledger import LedgerDB
        from vibe.cardano.testing.chain_blocks import open_volatile_db

        self._tmp = tempfile.TemporaryDirectory(prefix="vibe-blockdiff-")
        root = Path(self._tmp.name)
        self._db = ChainDB(
            immutable_db=ImmutableDB(base_dir=root / "immutable", epoch_size=1000),
            volatile_db=open_volatile_db(),
            ledger_db=LedgerDB(k=k),
            k=k,
        )
        self._db.start_chain_sel_runner()

    def add_block(self, block_cbor: bytes) -> None:
        """Give one disk-encoded block to chain selection and wait for it."""
        from vibe.cardano.serialization import legacy_cbor
        from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

        hdr = decode_cardano_disk_block(block_cbor).header
        prev = getattr(hdr.prev_hash, "hash", None)  # BlockHash h, or GenesisHash
        self._db.add_block(
            slot=hdr.slot,
            block_hash=hdr.hash,
            predecessor_hash=prev if prev is not None else b"\x00" * 32,
            block_number=hdr.block_no,
            cbor_bytes=block_cbor,
            # The wrapped header the block-fetch path passes: ``[era - 1, #6.24(header)]``.
            header_cbor=[hdr.disk_tag - 1, legacy_cbor.CBORTag(24, hdr.raw)],
            vrf_output=None,
        )

    def tip(self) -> Any:
        """The selected chain's tip as ``vibe.cardano.network.block.Tip``."""
        from vibe.cardano.network.block import TIP_GENESIS, Point, Tip

        t = self._db._tip
        if t is None:
            return TIP_GENESIS
        return Tip(Point(t.slot, t.block_hash), t.block_number)

    def digests(self) -> Any:
        """Not available on the legacy path (no ``ExtLedgerState``)."""
        raise NotImplementedError("the legacy ChainDB holds no ExtLedgerState (m7.6.3b/m7.6.8)")

    def close(self) -> None:
        """Stop the chain-selection runner and remove the temporary directory."""
        self._db.stop_chain_sel_runner()
        self._db.close()
        self._tmp.cleanup()


class _ImmutableTip:
    """The ImmutableDB as ChainSel reads it: ``getTip`` (``getTipAnchor``, ChainSel.hs:158-163)."""

    def __init__(self, tip: Any) -> None:
        self._tip = tip

    def get_tip(self) -> Any:
        return self._tip


class _RecordingPunishment:
    """An ``InvalidBlockPunishment`` that records each ``enact`` (InvalidBlockPunishment.hs:31-46)."""

    def __init__(self, enacted: list[tuple[bytes, Any]], block_hash: bytes) -> None:
        self._enacted = enacted
        self._hash = block_hash

    async def enact(self, invalidity: Any) -> None:
        self._enacted.append((self._hash, invalidity))


def _devnet_top_level_config(config: Path) -> Any:
    """The ``pInfoConfig`` fields ChainSel and header validation read, from a node configuration.

    ``ledger`` is ``cardano_ledger_config`` of the genesis files; ``protocol``
    a ``HardForkConsensusConfig`` with ``k`` the Shelley genesis
    ``securityParam`` and, for the Praos eras (Babbage, Conway), the
    ``praosParams`` of ``protocolInfoCardano``: ``sgSlotsPerKESPeriod``,
    ``mkActiveSlotCoeff sgActiveSlotsCoeff``, ``sgSecurityParam``,
    ``sgMaxKESEvolutions`` and ``MaxMajorProtVer (pvMajor
    cardanoProtocolVersion)``. The TPraos eras' entries are placeholders:
    no block of the devnet chain is from them. Private to :class:`ChainSelSink`
    until m7.3.16's ``protocol_info_cardano`` gives ``pinfo_config``.

    Haskell: ``protocolInfoCardano`` (ouroboros-consensus-cardano
    ``Ouroboros/Consensus/Cardano/Node.hs:495-1052``; ``maxMajorProtVer``
    :588, ``praosParams`` :627-641, Babbage's window :731-741).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        max_major_prot_ver,
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkConsensusConfig
    from vibe.cardano.consensus.ledger.extended import TopLevelConfig
    from vibe.cardano.consensus.protocol.praos import mk_praos_params
    from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
    from vibe.cardano.node.cardano_config import build_node_configuration

    npc = build_node_configuration(["run", "--config", str(config)])
    params = read_cardano_protocol_params(npc.protocol_config)
    ledger = cardano_ledger_config(params)
    genesis = params.cardano_ledger_transition_config.shelley_genesis
    k = genesis.sg_security_param
    per_era: list[Any] = [None] * len(ledger.per_era)
    for era in (CardanoEra.BABBAGE, CardanoEra.CONWAY):
        per_era[era] = mk_praos_params(
            era,
            slots_per_kes_period=genesis.sg_slots_per_kes_period,
            active_slots_coeff=genesis.sg_active_slot_coeff,
            security_param=k,
            max_kes_evolutions=genesis.sg_max_kes_evolutions,
            max_major_pv=MaxMajorProtVer(max_major_prot_ver(params)),
        )
    protocol = HardForkConsensusConfig(k, ledger.shape, tuple(per_era))
    return TopLevelConfig(
        protocol=protocol, ledger=ledger, block=None, codec=None, storage=None, checkpoints={}
    )


class ChainSelSink:
    """:class:`~vibe.tools.oracle.types.VibeChainSink` over the ported ChainSel (the cutover's chain sink).

    A test adapter, never on the live path. ``chain_dir`` is a frozen block
    differential chain (``devnet-conway-chain``): its ``env/configuration.yaml``
    and the db-analyser snapshot ``snapshot/0_db-analyser/state`` (tip: block 0
    at slot 0). The sink assembles what ``openDBInternal`` would, minimally:

    * the ``TopLevelConfig`` (:func:`_devnet_top_level_config`) and its
      ``cardano_chain_sel_config``;
    * the V2 LedgerDB (in-memory backend) on that snapshot's ``ExtLedgerState``,
      ``k`` the genesis ``securityParam``, the Cardano ``ExtLedgerApplyBlock``
      (the forker's ``tickThenApply``: ``applyHelper`` runs the ledger, then
      ``validateHeader``). The tables are empty: every block of the chain has
      an empty body, so ``getBlockKeySets`` reads nothing;
    * the VolatileDB on an in-memory file system with
      :class:`~vibe.cardano.storage.volatile_db.hard_fork_codec.HardForkVolatileCodec`
      and no integrity check (nothing here reads ``GetVerifiedBlock``);
    * an ImmutableDB stand-in holding only its tip, block 0;
    * ``ChainSelCdb`` with an empty ``cdbChain`` anchored at block 0, the
      pipelining initial state and an empty invalid-block map.

    :meth:`add_block` is ``addBlockAsync`` and one ``addBlockRunner`` round
    (``getChainSelMessage``, ``chainSelSync``, ``processedChainSelMessage``),
    waiting for ``blockProcessed``. Every block runs with the Conway era ledger
    set to the reapply-only placeholder (``with_era_ledgers``, per call): it
    never rejects and never changes the ``NewEpochState``, which is the right
    ledger for this chain only because its blocks are empty (the body
    mutations stay out of chain scenarios). ``digests`` raises: the ledger
    half is that placeholder until M7.4.25.

    Replaced by 6.7b's ``open_db`` (the assembly) and M7.4.25 (the ledger half).

    Haskell: ``addBlockAsync`` (Storage/ChainDB/Impl/ChainSel.hs:292-299),
    ``chainSelSync`` (:419-486), ``getTipPoint`` (Storage/ChainDB/Impl/Query.hs:230-235).
    """

    def __init__(self, chain_dir: Path) -> None:
        from vibe.cardano.consensus.hardfork.cardano import chain_sel as cs
        from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg
        from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
        from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_from_block
        from vibe.cardano.network.blockfetch.consensus_interface import (
            ChainSelStarvationOngoing,
            initial_with_fingerprint,
        )
        from vibe.cardano.storage.chain_db.chain_sel import ChainSelCdb
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            ChainVar,
            InternalChain,
            Var,
            new_chain_sel_queue,
        )
        from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv
        from vibe.cardano.storage.immutable_db.api import BlockComponent, Tip
        from vibe.cardano.storage.ledger_db import ext_ledger as xl
        from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
        from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
        from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
        from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
        from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
        from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
        from vibe.cardano.testing.fakes.fs import SimHasFS

        self.top_level_config = _devnet_top_level_config(chain_dir / "env/configuration.yaml")
        k = self.top_level_config.protocol.k
        cfg = cs.cardano_chain_sel_config(self.top_level_config)
        self.codec = HardForkVolatileCodec()
        genesis = decode_ext_ledger_state(
            (chain_dir / "snapshot/0_db-analyser/state").read_bytes()
        )
        first = self.codec.decode_disk(read_immutable(chain_dir / "immutable")[0].raw)
        f = first.get_header_fields()
        if (genesis.header_state.header_state_tip.ann_tip_slot_no, f.block_no) != (f.slot, 0):
            raise ValueError("the slot-0 snapshot is not the state after block 0")
        self._vol = open_volatile_db(
            VolatileDbArgs(check_integrity=lambda _b: True, codec=self.codec, has_fs=SimHasFS())
        )
        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=k,
            ledger_db_cfg=xl.ExtLedgerApplyBlock(ExtLedgerCfg(self.top_level_config)),
            ledger_db_cfg_compute_ledger_events=None,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=lambda: (genesis, {}),
            lgr_backend_args=InMemoryArgs(upgrade=xl.upgrade_tables),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)
        vol = self._vol

        def resolve(rp: Any) -> Any:
            return vol.get_block_component(BlockComponent.GET_BLOCK, rp.hash)

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(k), res)
        self._ldb, _ = init.mk_ledger_db(init.init_from_genesis())
        imm = _ImmutableTip(Tip(f.slot, False, f.block_no, f.hash))
        self.trace: list[Any] = []
        self.punishments: list[tuple[bytes, Any]] = []
        env: Any = FollowerEnv(imm, vol, unnest=self.codec.get_nested_ctxt)
        frag: Any = AnchoredFragment.empty(anchor_from_block(first))
        self.cdb = ChainSelCdb(
            cdb_immutable_db=imm,
            cdb_volatile_db=vol,
            cdb_ledger_db=self._ldb,
            cdb_chain=ChainVar(env, InternalChain(frag, frag)),
            cdb_tentative_state=Var(cfg.pipelining.initial_tentative_header_state()),
            cdb_invalid=Var(initial_with_fingerprint({})),
            cdb_top_level_config=cfg,
            cdb_tracer=self.trace.append,
            cdb_chain_sel_queue=new_chain_sel_queue(4),
            cdb_chain_sel_starvation=Var(ChainSelStarvationOngoing()),
        )

    def add_block(self, block_cbor: bytes) -> None:
        """Decode a disk block with the codec and give it to ChainSel; wait until processed."""
        import asyncio

        from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
        from vibe.cardano.consensus.hardfork.combinator.ledger import with_era_ledgers
        from vibe.cardano.consensus.hardfork.combinator.reapply_only import ReapplyOnlyEraLedger
        from vibe.cardano.storage.chain_db.chain_sel import add_block_async, chain_sel_sync
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            get_chain_sel_message,
            processed_chain_sel_message,
        )

        blk = self.codec.decode_disk(block_cbor)
        cdb = self.cdb
        punish = _RecordingPunishment(self.punishments, blk.get_header_fields().hash)

        async def one_round() -> None:
            promise = await add_block_async(cdb, punish, blk)
            msg = get_chain_sel_message(
                self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
            )
            await chain_sel_sync(cdb, msg)
            processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
            await promise.block_processed()

        with with_era_ledgers({CardanoEra.CONWAY: ReapplyOnlyEraLedger("Conway")}):
            asyncio.run(one_round())

    def tip(self) -> Any:
        """``getTipPoint`` and the head's block number, as ``vibe.cardano.network.block.Tip``."""
        from vibe.cardano.network.block import Point, Tip
        from vibe.cardano.storage.chain_db.chain_sel import get_tip_point

        pt = get_tip_point(self.cdb)
        block_no = self.cdb.cdb_chain.read().ic_without_time.head_block_no()
        return Tip(Point(pt.slot, pt.hash), block_no)

    def current_ledger(self) -> Any:
        """The LedgerDB's current ``ExtLedgerState`` (``getVolatileTip``)."""
        return self._ldb.get_volatile_tip()

    def events(self) -> list[Any]:
        """The ``TraceAddBlockEvent`` payloads, in order."""
        from vibe.cardano.storage.chain_db.chain_sel_types import AddBlockTraceEvent

        return [e.event for e in self.trace if isinstance(e, AddBlockTraceEvent)]

    def digests(self) -> Any:
        """Not available: the ledger half is the reapply-only placeholder until M7.4.25."""
        raise NotImplementedError(
            "the ported chain sink's era ledger is the reapply-only placeholder; ledger "
            "digests need the Conway ledger of M7.4.25 (m7.4.25-shelley-ledger-glue)"
        )

    def close(self) -> None:
        """Close the VolatileDB and the LedgerDB."""
        self._vol.close_db()
        self._ldb.close_db()


class LibraryExtLedgerSink:
    """:class:`VibeLedgerSink` over vibe's extended ledger library.

    The configuration is ``protocol_info_cardano`` of the node configuration's
    genesis files (``vibe.cardano.consensus.hardfork.cardano``), the state
    ``decode_ext_ledger_state`` of the snapshot's ``state`` file, the block
    ``decode_disk_block_bytes`` of its disk bytes, and the application
    ``tick_then_apply``/``tick_then_reapply``
    (``vibe.cardano.consensus.ledger.extended``). Until m7.3.16
    (``protocol_info_cardano``), m7.3.13 (the HFC ``ExtLedgerState`` apply) and
    m7.4.22/m7.4.25 (BBODY and LEDGERS behind it) land, ``load`` or ``apply``
    raises ``NotImplementedError``; the tests register that as a strict xfail.

    Haskell: ``tickThenApply``/``tickThenReapply`` (Ledger/Abstract.hs:244-262)
    as the LedgerDB forker runs them (Storage/LedgerDB/Forker.hs:424-457).
    """

    def __init__(self, config: Path) -> None:
        self._config_path = config
        self._cfg: Any = None

    def _ext_cfg(self) -> Any:
        if self._cfg is None:
            from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
            from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
                read_cardano_protocol_params,
            )
            from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg
            from vibe.cardano.node.cardano_config import build_node_configuration
            from vibe.cardano.storage.fs.api import MountPoint
            from vibe.cardano.storage.fs.io import io_has_fs

            npc = build_node_configuration(["run", "--config", str(self._config_path)])
            params = read_cardano_protocol_params(npc.protocol_config)
            info = protocol_info_cardano(
                io_has_fs(MountPoint(str(self._config_path.parent))), params
            )
            self._cfg = ExtLedgerCfg(info.pinfo_config)
        return self._cfg

    def load(self, snapshot: Path) -> Any:
        """``decode_ext_ledger_state`` of ``snapshot/state`` (the tables are m7.6.3's)."""
        from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state

        self._ext_cfg()
        return decode_ext_ledger_state((snapshot / "state").read_bytes())

    def apply(self, state: Any, block: bytes, mode: Mode) -> VibeVerdict:
        """``tick_then_apply`` (validate) or ``tick_then_reapply`` (reapply)."""
        from vibe.cardano.consensus.ledger.extended import (
            ComputeLedgerEvents,
            ExtValidationError,
            tick_then_apply,
            tick_then_reapply,
        )
        from vibe.cardano.serialization.cardano_block import decode_disk_block_bytes

        cfg = self._ext_cfg()
        blk = decode_disk_block_bytes(block)
        f = tick_then_apply if mode == "validate" else tick_then_reapply
        try:
            new = f(ComputeLedgerEvents.OmitLedgerEvents, cfg, blk, state)
        except ExtValidationError as e:
            return VibeVerdict(False, vibe_err_path(e), str(e))
        return VibeVerdict(True, state=new)
