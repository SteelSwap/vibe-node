"""M7.2.7b: the node's ImmutableDB open with ``nodeCheckIntegrity`` and
Haskell's chunk geometry, against Haskell-written chunks.

Since M7.6.9d the node opens its stores through ``open_chain_db``; the
ImmutableDB here is opened with the arguments ``completeChainDbArgs`` gives it
(the HFC codec, the chunk info and the one ``node_check_integrity`` over
``HardForkBlock``, from ``cardano_storage_config``).

``openChainDB`` gives the ImmutableDB ``nodeImmutableDbChunkInfo`` and
``nodeCheckIntegrity`` (ouroboros-consensus-diffusion
Ouroboros/Consensus/Node.hs:869-879; ``immCheckIntegrity = checkIntegrity``,
Storage/ChainDB/Impl/Args.hs:201,211). Chunk validation calls the integrity
check only for a block whose secondary entry has no CRC or a different one
(``checkEntries`` in ``parseChunkFile``, Storage/ImmutableDB/Impl/Parser.hs:
95-175): a block a crash left without its index entry is kept when it
verifies, and truncated when it does not.

The expectations come from the files Haskell wrote (the secondary index of
each fixture chunk), db-analyser 11.2.4's ``--show-slot-block-no`` rows, and,
per block, ``verify_block_integrity``, which the ledger oracle checked
against Haskell's ``verifyBlockIntegrity`` on the same fixture blocks and on
the same KES-signature flips (tests/conformance/consensus/
test_block_integrity_oracle.py). db-analyser opens with ``const True``
(Cardano/Tools/DBAnalyser/Run.hs:195-201), which agrees with the real check
on genuine blocks, so the rebuilt index must equal Haskell's.
"""

from __future__ import annotations

import functools
import shutil
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator.init_storage import (
    CardanoStorageConfig,
    node_check_integrity,
)
from vibe.cardano.network.block import Origin
from vibe.cardano.node import chain_db_open as cdo
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage import cardano_disk
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import impl as imm_impl
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkImmutableCodec

from .byron_corpus import FIXTURE_DIR as PREPROD_IMMUTABLE
from .byron_corpus import PREPROD_CONFIG, ROWS
from .db_analyser import our_rows, parse_show_slot_block_no
from .haskell_db import FIXTURE_DIR, PREVIEW_CHUNK_INFO, entries_of

pytestmark = pytest.mark.conformance

REPO = Path(__file__).resolve().parents[5]
SHOW_SLOT_BLOCK_NO = FIXTURE_DIR.parent / "db-analyser" / "show-slot-block-no.txt"
DEVNET_CONFIG = REPO / "tests/conformance/vectors/block/devnet-conway-chain/env/configuration.yaml"

#: preview's ``slotsPerKESPeriod`` (shelley-genesis.json).
PREVIEW_SPKP = 129_600
#: The preview storage config: the fixture chunks hold no Byron block.
PREVIEW_STORAGE = cdo.NodeStorageConfig(
    chunk_info=PREVIEW_CHUNK_INFO, integrity=CardanoStorageConfig(PREVIEW_SPKP)
)

POLICIES = {
    "validate-all": ValidationPolicy.VALIDATE_ALL_CHUNKS,
    "most-recent": ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
}


def copy_chunks(src: Path, dest: Path, chunks: tuple[int, ...]) -> Path:
    dest.mkdir(parents=True)
    for c in chunks:
        for ext in ("chunk", "primary", "secondary"):
            shutil.copyfile(src / f"{c:05d}.{ext}", dest / f"{c:05d}.{ext}")
    return dest


def kes_signature_offset(chunk_bytes: bytes, block_offset: int, header_offset: int, size: int):
    """The offset in the chunk of the middle byte of a Shelley-based block's
    KES signature, found by decoding the header ``[header_body, signature]``
    (Praos ``Header``, cardano-ledger BlockHeader.hs:92-104): the signature's
    bytes end the header's bytes.
    """
    start = block_offset + header_offset
    header = chunk_bytes[start : start + size]
    _body, sig = cbor2.loads(header)
    assert isinstance(sig, bytes) and len(sig) == 448 and header.endswith(sig)
    return start + size - len(sig) // 2


def open_imm(imm_dir: Path, policy: ValidationPolicy, storage: cdo.NodeStorageConfig) -> Any:
    """The ImmutableDB as ``completeChainDbArgs`` builds it (Args.hs:177-247)."""
    return imm_impl.open_db(
        imm_impl.ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(imm_dir))),
            chunk_info=storage.chunk_info,
            codec_config=HardForkImmutableCodec(),
            check_integrity=functools.partial(node_check_integrity, storage.integrity),
            validation_policy=policy,
        )
    )


def open_node(imm_dir: Path, policy: ValidationPolicy) -> Any:
    return open_imm(imm_dir, policy, PREVIEW_STORAGE)


# ---------------------------------------------------------------------------
# A block without its secondary entry: kept when it verifies
# ---------------------------------------------------------------------------

#: (fixture run, the chunk whose .secondary is deleted, the policy that
#: validates it). ``ValidateAllChunks`` reads every chunk from chunk 0, so it
#: needs the run that starts at genesis; ``ValidateMostRecentChunk`` reads only
#: the last chunk (Validation.hs:137-180, 271-312).
MISSING_SECONDARY = {
    "validate-all/chunk-0": ((0, 1), 0, ValidationPolicy.VALIDATE_ALL_CHUNKS),
    "validate-all/chunk-1": ((0, 1), 1, ValidationPolicy.VALIDATE_ALL_CHUNKS),
    "most-recent/chunk-30381": (
        (30380, 30381),
        30381,
        ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
    ),
}


@pytest.mark.parametrize(
    ("run", "chunk", "policy"), MISSING_SECONDARY.values(), ids=list(MISSING_SECONDARY)
)
def test_missing_secondary_index_is_rebuilt_on_the_node_path(
    tmp_path: Path, run: tuple[int, ...], chunk: int, policy: ValidationPolicy
) -> None:
    """With the chunk's ``.secondary`` gone there are no expected CRCs, so
    every block of the chunk goes through ``isNotCorrupt``
    (Parser.hs:118-150). Every block is genuine, so every block is kept: the
    tip is Haskell's last block and the rebuilt index is byte-equal to the
    one Haskell wrote. With the fail-closed default (``integrity_unavailable``)
    the chunk would be truncated to nothing.
    """
    imm = copy_chunks(FIXTURE_DIR, tmp_path / "immutable", run)
    original = (imm / f"{chunk:05d}.secondary").read_bytes()
    chunk_bytes = {c: (imm / f"{c:05d}.chunk").read_bytes() for c in run}
    (imm / f"{chunk:05d}.secondary").unlink()

    db = open_node(imm, policy)
    try:
        tip = db.get_tip()
        last = entries_of(run[-1])[-1]
        assert not isinstance(tip, Origin)
        assert (tip.slot_no, tip.hash) == (last.block_or_ebb.slot, last.header_hash)
        if run == (0, 1):
            # db-analyser 11.2.4 on chunks 00000-00001: the same rows.
            expected = parse_show_slot_block_no(SHOW_SLOT_BLOCK_NO.read_text())
            assert our_rows(db) == expected
            assert (tip.block_no, tip.slot_no, tip.hash.hex()) == expected[-1]
    finally:
        db.close_db()
    assert (imm / f"{chunk:05d}.secondary").read_bytes() == original
    assert {c: (imm / f"{c:05d}.chunk").read_bytes() for c in run} == chunk_bytes


@pytest.mark.parametrize("i", [0, 7, -1], ids=["first", "seventh", "last"])
def test_corrupt_block_without_crc_is_truncated(tmp_path: Path, i: int) -> None:
    """As above, with one KES-signature byte of block ``i`` of chunk 30381
    flipped: ``verifyBlockIntegrity`` is ``False`` for it, so
    ``checkEntries`` stops there with ``ChunkErrCorrupt`` and the chunk is
    truncated at the block's offset, keeping blocks ``0..i-1``
    (Parser.hs:146-150; Validation.hs:395-470). The secondary index is
    rebuilt for the kept blocks, byte-equal to Haskell's first ``i`` entries.
    Not a db-analyser comparison (db-analyser opens with ``const True``):
    the per-block verdict is the oracle-checked ``verify_block_integrity``.
    """
    imm = copy_chunks(FIXTURE_DIR, tmp_path / "immutable", (30380, 30381))
    entries = entries_of(30381)
    i = i % len(entries)
    original_secondary = (imm / "30381.secondary").read_bytes()
    data = bytearray((imm / "30381.chunk").read_bytes())
    e = entries[i]
    data[kes_signature_offset(bytes(data), e.block_offset, e.header_offset, e.header_size)] ^= 0x01
    (imm / "30381.chunk").write_bytes(bytes(data))
    (imm / "30381.secondary").unlink()

    db = open_node(imm, ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK)
    try:
        tip = db.get_tip()
        if i == 0:
            # Nothing of 30381 is kept: the tip is chunk 30380's last block.
            last = entries_of(30380)[-1]
        else:
            last = entries[i - 1]
        assert not isinstance(tip, Origin)
        assert (tip.slot_no, tip.hash) == (last.block_or_ebb.slot, last.header_hash)
    finally:
        db.close_db()
    if i == 0:
        # An unusable most recent chunk: validateMostRecentChunk goes back to
        # the chunk before it and removes the files from 30381 on
        # (Validation.hs:285-305).
        assert sorted(p.name for p in imm.iterdir()) == [
            "30380.chunk",
            "30380.primary",
            "30380.secondary",
        ]
        return
    assert (imm / "30381.chunk").read_bytes() == bytes(data[: e.block_offset])
    assert (imm / "30381.secondary").read_bytes() == original_secondary[: 56 * i]


# ---------------------------------------------------------------------------
# Byron and EBBs on the node path (BHFC-10, STOR-IV-4)
# ---------------------------------------------------------------------------


@pytest.fixture
def preprod_storage(monkeypatch: pytest.MonkeyPatch) -> cdo.NodeStorageConfig:
    """The preprod storage config (``cardano_storage_config``) and the Byron
    codecs registered as ``run_node`` registers them: the Byron genesis's
    ``kEpochSlots`` (``mkByronCodecConfig``, Byron/Ledger/Config.hs:72-81), in
    fresh registries.
    """
    from vibe.cardano.consensus.byron.serialisation import (
        ByronCodecConfig,
        register_byron_codecs,
    )

    storage = cdo.cardano_storage_config(_protocol_params(PREPROD_CONFIG))
    assert storage.integrity.byron is not None
    epoch_slots = storage.integrity.byron.epoch_slots
    monkeypatch.setattr(cardano_disk, "_byron_epoch_slots", None)
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    register_byron_codecs(ByronCodecConfig(epoch_slots))
    cardano_disk.register_byron_codec_config(ByronCodecConfig(epoch_slots))
    return storage


@pytest.mark.parametrize("policy", POLICIES.values(), ids=list(POLICIES))
def test_node_path_streams_preprod_byron_chunks(
    tmp_path: Path, preprod_storage: cdo.NodeStorageConfig, policy: ValidationPolicy
) -> None:
    """The preprod chunks 00000-00003 (every Byron block, the genesis EBB
    first) opened as ``open_chain_db`` opens the ImmutableDB under both
    policies: streaming ``GET_HEADER`` gives db-analyser 11.2.4's 46 rows.
    Every block has its CRC, so the integrity check is never called.
    """
    imm = copy_chunks(PREPROD_IMMUTABLE, tmp_path / "immutable", (0, 1, 2, 3))
    db = open_imm(imm, policy, preprod_storage)
    try:
        expected = parse_show_slot_block_no(ROWS.read_text())
        assert len(expected) == 46
        assert expected[0][:2] == (0, 0)  # the genesis EBB
        assert our_rows(db) == expected
    finally:
        db.close_db()


def test_node_byron_block_config_is_the_genesis() -> None:
    """The Byron entry of the node's storage config, built as
    ``protocolInfoByron`` builds ``ByronStorageConfig (mkByronConfig
    compactedGenesisConfig ...)`` (Byron/Node.hs:236, 255-257): preprod's
    ``gdProtocolMagicId`` 1 and ``kEpochSlots`` 21600 (Byron/Ledger/Config.hs:
    59-66), both from the Byron genesis.
    """
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig

    storage = cdo.cardano_storage_config(_protocol_params(PREPROD_CONFIG))
    assert storage.integrity.byron == ByronBlockConfig(1, 21_600)
    assert storage.integrity.slots_per_kes_period == 129_600


def test_the_node_passes_one_integrity_check_to_both_stores() -> None:
    """``openChainDB`` passes one ``nodeCheckIntegrity (configStorage cfg)``
    as ``immCheckIntegrity`` and ``volCheckIntegrity``
    (ouroboros-consensus-diffusion Ouroboros/Consensus/Node.hs:869-879;
    ``completeChainDbArgs``, Args.hs:196-219; ``CardanoStorageConfig``'s Byron entry,
    Cardano/Node.hs:866-867). Without the Byron entry a restart after an
    unclean stop with Byron blocks in either store would raise
    ``NoByronStorageConfig`` where Haskell keeps or truncates.
    """
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig
    from vibe.cardano.storage.chain_db.args import complete_chain_db_args, default_args

    storage = cdo.cardano_storage_config(_protocol_params(PREPROD_CONFIG))
    check = functools.partial(node_check_integrity, storage.integrity)
    seen: dict[str, Any] = {}

    def mk(rel: Any) -> Any:
        return seen.setdefault(rel.path, object())

    args = complete_chain_db_args(
        registry=None,
        top_level_config=None,
        init_ledger=lambda: (None, {}),
        chunk_info=storage.chunk_info,
        check_integrity=check,
        mk_imm_fs=mk,
        mk_vol_fs=mk,
        snapshot_delay_rng=None,
        flavor_args=None,
        def_args=default_args(),
        imm_codec=None,
        vol_codec=None,
        lgr_config=None,  # type: ignore[arg-type]
    )
    assert args.imm_db_args.check_integrity is args.vol_db_args.check_integrity is check
    assert check.args[0].byron == ByronBlockConfig(1, 21_600)
    assert args.imm_db_args.chunk_info == simple_chunk_info(21_600)


# The Byron integrity check's verdicts on the node path (a block without its
# CRC kept or truncated, in both stores) are compared with cardano-node
# 11.2.4's own open in test_byron_node_integrity.py.


# ---------------------------------------------------------------------------
# Chunk geometry: Haskell's source of the number
# ---------------------------------------------------------------------------


def _protocol_params(config: Path):
    npc = build_node_configuration(["run", "--config", str(config)]).protocol_config
    return read_cardano_protocol_params(npc)


@pytest.mark.parametrize(
    ("config", "chunk_size"),
    [(PREPROD_CONFIG, 21_600), (DEVNET_CONFIG, 50)],
    ids=["preprod", "devnet"],
)
def test_chunk_info_is_the_byron_genesis_epoch_slots(config: Path, chunk_size: int) -> None:
    """``nodeImmutableDbChunkInfo`` of the HFC block is the first era's
    (HardFork/Combinator/Node/InitStorage.hs:21-28): for Cardano, Byron's
    ``simpleChunkInfo . kEpochSlots . gdK`` (Byron/Node.hs:313-319), 21600
    for preprod's ``protocolConsts.k = 2160`` and 50 for the devnet's k = 5.
    ``cardano_storage_config`` is the one computation since M7.6.9d.
    """
    assert cdo.cardano_storage_config(_protocol_params(config)).chunk_info == simple_chunk_info(
        chunk_size
    )
