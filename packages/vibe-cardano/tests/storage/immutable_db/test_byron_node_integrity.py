"""M7.2.7b: Byron ``nodeCheckIntegrity`` on the node's store opens, against
cardano-node 11.2.4's own open of the same databases.

The oracle is the Haskell node: ``capture_byron_node_integrity.py`` ran
``cardano-node run`` (11.2.4, the pinned image) on every database of
:mod:`.byron_integrity_cases` after an unclean stop, so its ChainDB opened
with ``ValidateAllChunks`` and ``ValidateAll`` and the real integrity check
(``nodeCheckIntegrity (configStorage cfg)``, ouroboros-consensus-diffusion
Ouroboros/Consensus/Node.hs:869-879; Byron's ``verifyBlockIntegrity .
getByronBlockConfig``, Byron/Node.hs:333). It froze, per case, the ImmutableDB
and VolatileDB trace events of the open, the tips the open reported and the
SHA-256 of every file left (``tests/fixtures/haskell-db/preprod/node-integrity.json``,
image and command in ``node-integrity.meta.json``).

Here each database is opened as the node's ``open_chain_db`` opens its stores
since M7.6.9d (``completeChainDbArgs``, storage/chain_db/args.py): the HFC
codecs (``HardForkImmutableCodec``, ``HardForkVolatileCodec``), the chunk info
and the one ``node_check_integrity`` over ``HardForkBlock`` with the
``CardanoStorageConfig`` that ``cardano_storage_config`` builds from the
preprod configuration (its Byron ``BlockConfig`` included), the Byron codecs
registered as ``run_node`` registers them, and ``ensureValidateAll``'s
policies. Each must leave Haskell's files byte for byte, reach Haskell's
ImmutableDB tip, keep the VolatileDB blocks up to Haskell's selected tip, and
trace the same validation events.

What the cases show (Haskell's verdicts):

* ``imm-no-secondary``: all 46 preprod Byron blocks, the genesis EBB
  included, pass the check and are kept; the rebuilt secondary indexes are
  Haskell's originals.
* ``imm-crc-*``: a CRC mismatch on an intact block (EBB, main block, the last
  block) keeps the block and rewrites the secondary index.
* ``imm-sig-*`` / ``imm-magic-0-1``: a bumped block-signature byte or header
  protocol magic fails the check: ``ChunkErrCorrupt`` truncates the chunk at
  the block and the later chunks go.
* ``imm-body-0-2``: a bumped body byte (the update proposal's signature; the
  header, its signature and its hash intact) fails ``blockMatchesHeader``
  (the header's ``proofUpdate``, Byron/Ledger/Integrity.hs:63-68,
  cardano-ledger Cardano/Chain/Block/Validation.hs:307-328): truncated there
  the same way.
* ``imm-ebb-prev-hash``: a corrupted EBB still passes (Haskell cannot check
  an EBB, Byron/Ledger/Integrity.hs:58-68); the chunk is truncated after it
  because the next block no longer lines up (``ChunkErrHashMismatch``).
  (The node then fails in ledger replay over the corrupted EBB, exit code 1,
  after the ChainDB's stores opened.)
* ``vol-*``: under ``ValidateAll`` every VolatileDB block is checked; a bad
  signature or magic truncates the file at that block (``BlockCorruptedErr``).
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.combinator.init_storage import node_check_integrity
from vibe.cardano.network.block import ORIGIN, BlockHash, ChainHash
from vibe.cardano.node.chain_db_open import NodeStorageConfig, cardano_storage_config
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage import cardano_disk
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import impl as imm_impl
from vibe.cardano.storage.immutable_db import types as t
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db import impl as vol_impl
from vibe.cardano.storage.volatile_db import types as vt
from vibe.cardano.storage.volatile_db.hard_fork_codec import (
    HardForkImmutableCodec,
    HardForkVolatileCodec,
)

from .byron_corpus import EPOCH_SLOTS, PREPROD_CONFIG, PREPROD_DIR, entries
from .byron_integrity_cases import VOLATILE_FILE, Case, cases

pytestmark = pytest.mark.conformance

VECTORS = PREPROD_DIR / "node-integrity.json"


@functools.cache
def vectors() -> dict[str, dict[str, Any]]:
    return {r["case"]: r for r in json.loads(VECTORS.read_text())}


CASES = {c.id: c for c in cases()}


def _sha256s(files: dict[str, bytes]) -> dict[str, str]:
    return {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}


def test_every_case_has_a_vector() -> None:
    """The frozen capture and the cases are the same set, and each case
    rebuilds byte for byte the database Haskell opened (the capture hashed
    every input file it wrote), so a drift in the cases cannot pass against
    a stale capture.
    """
    assert set(vectors()) == set(CASES)
    assert len(CASES) == 14
    for case_id, case in CASES.items():
        want = vectors()[case_id]["inputs"]
        assert want == {
            "immutable": _sha256s(case.immutable),
            "volatile": _sha256s(case.volatile),
        }, case_id


@pytest.fixture
def node_storage(monkeypatch: pytest.MonkeyPatch) -> NodeStorageConfig:
    """The node's storage set-up from the preprod configuration
    (``cardano_storage_config``: the chunk info and the ``CardanoStorageConfig``
    with its Byron ``BlockConfig``), and the Byron codecs registered as
    ``run_node`` registers them. The protocol magic and the chunk size must
    come from the Byron genesis (``protocolInfoByron``'s ``compactedGenesisConfig``
    and ``blockConfig``, Byron/Node.hs:255-257; ``byronProtocolMagicId``,
    ``byronProtocolMagic`` and ``byronEpochSlots``, Byron/Ledger/Config.hs:59-66).
    """
    from vibe.cardano.consensus.byron.serialisation import (
        ByronCodecConfig,
        register_byron_codecs,
    )
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration

    npc = build_node_configuration(["run", "--config", str(PREPROD_CONFIG)]).protocol_config
    storage = cardano_storage_config(read_cardano_protocol_params(npc))
    byron = storage.integrity.byron
    assert byron is not None
    assert (byron.protocol_magic_id, byron.epoch_slots) == (1, EPOCH_SLOTS)
    assert storage.chunk_info == simple_chunk_info(EPOCH_SLOTS)
    monkeypatch.setattr(cardano_disk, "_byron_epoch_slots", None)
    # Fresh HFC registries, so each test registers Byron's as the boot does once.
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    register_byron_codecs(ByronCodecConfig(byron.epoch_slots))
    cardano_disk.register_byron_codec_config(ByronCodecConfig(byron.epoch_slots))
    return storage


def _open_imm(d: Path, storage: NodeStorageConfig) -> Any:
    """The ImmutableDB as ``completeChainDbArgs`` builds it, under ``ValidateAllChunks``."""
    return imm_impl.open_db(
        imm_impl.ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            chunk_info=storage.chunk_info,
            codec_config=HardForkImmutableCodec(),
            check_integrity=functools.partial(node_check_integrity, storage.integrity),
            validation_policy=ValidationPolicy.VALIDATE_ALL_CHUNKS,
        )
    )


def _open_vol(d: Path, storage: NodeStorageConfig) -> Any:
    """The VolatileDB as ``completeChainDbArgs`` builds it, under ``ValidateAll``."""
    return vol_impl.open_db(
        vol_impl.VolatileDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            codec=HardForkVolatileCodec(),
            check_integrity=functools.partial(node_check_integrity, storage.integrity),
            validation_policy=vt.BlockValidationPolicy.VALIDATE_ALL,
        )
    )


def _traced(monkeypatch: pytest.MonkeyPatch, module: Any, events: list[object]) -> None:
    """Record the trace of ``module.open_db`` as the node's opener calls it
    (its own tracer still runs).
    """
    real = module.open_db

    def open_db(args: Any) -> Any:
        node_tracer = args.tracer

        def tee(ev: object) -> None:
            events.append(ev)
            if node_tracer is not None:
                node_tracer(ev)

        return real(dataclasses.replace(args, tracer=tee))

    monkeypatch.setattr(module, "open_db", open_db)


def _write(d: Path, files: dict[str, bytes]) -> None:
    d.mkdir(parents=True)
    for file_name, data in files.items():
        (d / file_name).write_bytes(data)


def _left(d: Path) -> dict[str, str]:
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(d.iterdir())
        if p.is_file()
    }


# ---------------------------------------------------------------------------
# Haskell's MachineFormat events and ours, in one shape
# ---------------------------------------------------------------------------


def _latin1(s: str) -> bytes:
    """A raw hash the trace renders with ``Text.decodeLatin1 . toRawHash``."""
    return s.encode("latin-1")


def _chain_hash(h: ChainHash) -> str:
    return h.hash.hex() if isinstance(h, BlockHash) else "genesis"


def haskell_event(e: dict[str, Any]) -> tuple:
    """One ImmutableDB / VolatileDB event of the capture
    (ouroboros-consensus tracing Ouroboros/Consensus/Tracing/ChainDB.hs
    ``forMachine``: ImmDB events 2812-2830, chunk validation 3033-3104,
    VolatileDB ``Truncate`` 3264-3270).
    """
    ns, d = e["ns"].rsplit(".", 1)[-1], e["data"]
    kind = d["kind"]
    if ns == "StartedValidatingChunk":
        return (ns, int(d["initialChunk"]), int(d["finalChunk"]))
    if ns == "InvalidChunkFile":
        chunk = int(d["chunkNo"])
        if kind.endswith("ChunkErrCorrupt"):
            # renderPointForDetails DDetailed: "<hash>@<slot>"
            h, slot = d["block"].split("@")
            return (ns, chunk, "ChunkErrCorrupt", h, int(slot))
        if kind.endswith("ChunkErrHashMismatch"):
            prev = d["prevHashOfBlock"]
            prev_hex = "genesis" if prev == "genesis" else _latin1(prev).hex()
            return (ns, chunk, "ChunkErrHashMismatch", _latin1(d["hashPrevBlock"]).hex(), prev_hex)
        return (ns, chunk, "ChunkErrRead")
    if ns in {
        "ValidatedChunk",
        "MissingChunkFile",
        "MissingPrimaryIndex",
        "MissingSecondaryIndex",
        "InvalidPrimaryIndex",
        "InvalidSecondaryIndex",
        "RewritePrimaryIndex",
        "RewriteSecondaryIndex",
    }:
        return (ns, int(d["chunkNo"]))
    if ns == "ChunkFileDoesntFit":
        return (ns, _latin1(d["expectedPrevHash"]).hex(), _latin1(d["actualPrevHash"]).hex())
    if ns == "ValidatedLastLocation":
        return (ns, int(d["chunkNo"]), d["immTip"], int(d["blockNo"]))
    if ns == "NoValidLastLocation":
        return (ns,)
    if ns == "Truncate":
        offset = int(d["blockOffset"].removeprefix("BlockOffset {unBlockOffset = ").rstrip("}"))
        err, _, h = d["parserError"].partition(" ")
        return (ns, d["file"], offset, err, h)
    raise AssertionError(f"an event the cases do not produce: {e}")


def our_event(ev: object) -> tuple | None:
    """The same shape for our trace events; ``None`` for the ones the
    capture filtered out (the cache's, ``DBClosed``).
    """
    match ev:
        case t.ChunkValidationEvent(event=inner):
            name = type(inner).__name__
            match inner:
                case t.StartedValidatingChunk(chunk=c, validate_to=to):
                    return (name, c, to)
                case t.InvalidChunkFile(chunk=c, error=t.ChunkErrCorrupt(point=p)):
                    return (name, c, "ChunkErrCorrupt", p.hash.hex(), p.slot)
                case t.InvalidChunkFile(chunk=c, error=t.ChunkErrHashMismatch() as err):
                    return (
                        name,
                        c,
                        "ChunkErrHashMismatch",
                        err.prev_block_hash.hex(),
                        _chain_hash(err.prev_hash),
                    )
                case t.InvalidChunkFile(chunk=c):
                    return (name, c, "ChunkErrRead")
                case _:
                    return (name, inner.chunk)  # type: ignore[attr-defined]
        case t.ChunkFileDoesntFit(expected=e, actual=a):
            return ("ChunkFileDoesntFit", _chain_hash(e), _chain_hash(a))
        case t.ValidatedLastLocation(chunk=c, tip=tip):
            return ("ValidatedLastLocation", c, tip.hash.hex(), tip.block_no)  # type: ignore[attr-defined]
        case t.NoValidLastLocation():
            return ("NoValidLastLocation",)
        case vt.Truncate(error=vt.BlockCorruptedErr(hash=h), path=p, offset=o):
            return ("Truncate", p.fs_path_to_list[-1], o, "BlockCorruptedErr", h.hex())
        case vt.Truncate(error=err, path=p, offset=o):
            return ("Truncate", p.fs_path_to_list[-1], o, type(err).__name__, "")
    return None


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------


def _open_case(
    tmp_path: Path, case: Case, storage: NodeStorageConfig, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    db = tmp_path / case.id
    _write(db / "immutable", case.immutable)
    _write(db / "volatile", case.volatile)
    events: list[object] = []
    _traced(monkeypatch, imm_impl, events)
    _traced(monkeypatch, vol_impl, events)
    imm = _open_imm(db / "immutable", storage)
    try:
        vol = _open_vol(db / "volatile", storage)
        try:
            info_of = vol.get_block_info()
            tip = imm.get_tip()
        finally:
            vol.close_db()
    finally:
        imm.close_db()
    return {
        "events": [e for e in map(our_event, events) if e is not None],
        "imm_tip": tip,
        "info_of": info_of,
        "immutable": _left(db / "immutable"),
        "volatile": _left(db / "volatile"),
    }


def _haskell_point(p: dict[str, Any]) -> tuple[int, str] | None:
    return None if p["kind"] == "GenesisPoint" else (p["slot"], p["headerHash"])


@pytest.mark.parametrize("case_id", list(CASES))
def test_node_open_is_cardano_nodes(
    tmp_path: Path, case_id: str, node_storage: NodeStorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The node's ImmutableDB and VolatileDB opens of each case leave
    cardano-node 11.2.4's files and tips and trace its validation events.
    """
    want = vectors()[case_id]
    got = _open_case(tmp_path, CASES[case_id], node_storage, monkeypatch)

    assert got["events"] == [haskell_event(e) for e in want["events"]], case_id
    assert got["immutable"] == want["immutable"], case_id
    assert got["volatile"] == want["volatile"], case_id
    tip = got["imm_tip"]
    ours = None if tip is ORIGIN else (tip.slot_no, tip.hash.hex())
    assert ours == _haskell_point(want["opened_immutable_tip"]), case_id


VOLATILE_CASES = {cid: c for cid, c in CASES.items() if c.volatile}


@pytest.mark.parametrize("case_id", list(VOLATILE_CASES))
def test_volatile_blocks_kept_are_cardano_nodes(
    tmp_path: Path, case_id: str, node_storage: NodeStorageConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The VolatileDB keeps exactly the file's blocks up to the tip Haskell's
    initial chain selection reached over them (``OpenedDB``): every block is
    a genuine preprod block, so Haskell selects every block it kept, and the
    first block it dropped is the one the check failed.
    """
    case = VOLATILE_CASES[case_id]
    want = vectors()[case_id]
    got = _open_case(tmp_path, case, node_storage, monkeypatch)
    chunk = 0 if case_id == "vol-chunk0" else 3
    hashes = [e.header_hash for e in entries(chunk)]
    _slot, tip_hex = _haskell_point(want["opened_tip"])  # type: ignore[misc]
    n = hashes.index(bytes.fromhex(tip_hex)) + 1
    info_of = got["info_of"]
    assert [info_of(h) is not None for h in hashes] == [i < n for i in range(len(hashes))]
    assert len(case.volatile[VOLATILE_FILE]) > 0


def test_a_byron_block_without_the_byron_config_is_refused(
    tmp_path: Path, node_storage: NodeStorageConfig
) -> None:
    """A storage config built without a Byron genesis cannot answer for a
    Byron block (Haskell's ``CardanoStorageConfig`` always has the entry,
    Cardano/Node.hs:866-867): the open raises before it changes a file.
    """
    from vibe.cardano.consensus.hardfork.combinator.init_storage import NoByronStorageConfig

    case = CASES["imm-no-secondary"]
    _write(tmp_path / "immutable", case.immutable)
    before = _left(tmp_path / "immutable")
    no_byron = dataclasses.replace(
        node_storage, integrity=dataclasses.replace(node_storage.integrity, byron=None)
    )
    with pytest.raises(NoByronStorageConfig):
        _open_imm(tmp_path / "immutable", no_byron)
    assert _left(tmp_path / "immutable") == before
