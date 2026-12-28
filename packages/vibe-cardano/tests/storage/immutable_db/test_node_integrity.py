"""M7.2.7b: the node's ImmutableDB open with ``nodeCheckIntegrity`` and
Haskell's chunk geometry, against Haskell-written chunks.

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

import shutil
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.network.block import Origin
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.run import (
    _open_immutable_db,
    node_byron_block_config,
    node_immutable_db_chunk_info,
)
from vibe.cardano.storage import cardano_disk
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info, simple_chunk_info
from vibe.cardano.storage.immutable_db.types import ValidationPolicy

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
#: preprod's ``slotsPerKESPeriod`` (shelley-genesis.json).
PREPROD_SPKP = 129_600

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


def open_node(imm_dir: Path, policy: ValidationPolicy, chunk_info=PREVIEW_CHUNK_INFO):
    return _open_immutable_db(imm_dir, chunk_info, policy, PREVIEW_SPKP)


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
def byron_registered(monkeypatch: pytest.MonkeyPatch) -> int:
    """The Byron codec config registered as ``run_node`` registers it: the
    preprod Byron genesis's ``kEpochSlots`` (``mkByronCodecConfig``,
    Byron/Ledger/Config.hs:72-81), restored afterwards.
    """
    from vibe.cardano.consensus.byron.serialisation import ByronCodecConfig
    from vibe.cardano.node.protocol.byron import read_genesis

    genesis, _hash = read_genesis(str(PREPROD_CONFIG.parent / "byron-genesis.json"), None)
    monkeypatch.setattr(cardano_disk, "_byron_epoch_slots", None)
    cardano_disk.register_byron_codec_config(ByronCodecConfig(genesis.epoch_slots))
    return genesis.epoch_slots


@pytest.mark.parametrize("policy", POLICIES.values(), ids=list(POLICIES))
def test_node_path_streams_preprod_byron_chunks(
    tmp_path: Path, byron_registered: int, policy: ValidationPolicy
) -> None:
    """The preprod chunks 00000-00003 (every Byron block, the genesis EBB
    first) opened through the node's ``_open_immutable_db`` under both
    policies: streaming ``GET_HEADER`` gives db-analyser 11.2.4's 46 rows.
    Every block has its CRC, so the integrity check is never called.
    """
    imm = copy_chunks(PREPROD_IMMUTABLE, tmp_path / "immutable", (0, 1, 2, 3))
    db = _open_immutable_db(imm, simple_chunk_info(byron_registered), policy, PREPROD_SPKP)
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
    59-66). Both come from the Byron genesis, not the NodeConfig's own
    ``network_magic`` and ``security_param`` (set apart here, 42 and 7, so a
    build from those fails). A config without the genesis files has none.
    """
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig

    cfg = NodeConfig(
        network_magic=42,
        security_param=7,
        cardano_protocol_params=_protocol_params(PREPROD_CONFIG),
    )
    assert node_byron_block_config(cfg) == ByronBlockConfig(1, 21_600)
    assert node_byron_block_config(NodeConfig(network_magic=2, security_param=432)) is None


class _Stop(Exception):
    """Ends the legacy open once both stores' openers have been called."""


def test_the_node_passes_one_byron_config_to_both_stores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The node's own call site: ``_legacy_open_chain_db_and_ledger`` (via
    ``_legacy_async_init``) builds the Byron entry from the config's Byron
    genesis and gives the same object to the ImmutableDB and the VolatileDB
    opener, as ``openChainDB`` passes one ``nodeCheckIntegrity (configStorage
    cfg)`` as ``immCheckIntegrity`` and ``volCheckIntegrity``
    (ouroboros-consensus-diffusion Ouroboros/Consensus/Node.hs:869-879;
    ``CardanoStorageConfig``'s Byron entry, Cardano/Node.hs:866-867). Without
    it a restart after an unclean stop with Byron blocks in either store
    would raise ``NoByronStorageConfig`` where Haskell keeps or truncates.
    The NodeConfig's own magic and ``k`` differ from preprod's (42, 7).
    """
    from vibe.cardano.consensus.byron.integrity import ByronBlockConfig
    from vibe.cardano.node import run
    from vibe.cardano.node.run import ChainDbArgs

    seen: dict[str, object] = {}

    def fake_immutable(*args: object) -> object:
        seen["immutable"] = args[4]
        return object()

    def fake_volatile(*args: object) -> None:
        seen["volatile"] = args[3]
        raise _Stop

    monkeypatch.setattr(run, "_open_immutable_db", fake_immutable)
    monkeypatch.setattr(run, "_open_volatile_db", fake_volatile)
    cfg = NodeConfig(
        network_magic=42,
        security_param=7,
        db_path=tmp_path / "db",
        cardano_protocol_params=_protocol_params(PREPROD_CONFIG),
    )
    with pytest.raises(_Stop):
        run._legacy_open_chain_db_and_ledger(cfg, ChainDbArgs().ensure_validate_all())
    assert seen["immutable"] == ByronBlockConfig(1, 21_600)
    assert seen["volatile"] is seen["immutable"]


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
    ("config", "security_param", "chunk_size"),
    [
        (PREPROD_CONFIG, 2160, 21_600),
        (DEVNET_CONFIG, 5, 50),
        # The Byron genesis wins over the Shelley k: the HFC takes the first
        # era's chunk info.
        (PREPROD_CONFIG, 999, 21_600),
    ],
    ids=["preprod", "devnet", "byron-k-wins"],
)
def test_chunk_info_is_the_byron_genesis_epoch_slots(
    config: Path, security_param: int, chunk_size: int
) -> None:
    """``nodeImmutableDbChunkInfo`` of the HFC block is the first era's
    (HardFork/Combinator/Node/InitStorage.hs:21-28): for Cardano, Byron's
    ``simpleChunkInfo . kEpochSlots . gdK`` (Byron/Node.hs:313-319), 21600
    for preprod's ``protocolConsts.k = 2160`` and 50 for the devnet's k = 5.
    """
    cfg = NodeConfig(
        network_magic=1,
        security_param=security_param,
        cardano_protocol_params=_protocol_params(config),
    )
    assert node_immutable_db_chunk_info(cfg) == simple_chunk_info(chunk_size)


def test_chunk_info_without_genesis_is_ten_k() -> None:
    """A config built without the genesis files (tests): Shelley's
    ``simpleChunkInfo . EpochSize . (* 10) . maxRollbacks``
    (Shelley/Node/Common.hs:101-111), the same number on every Cardano net.
    """
    assert node_immutable_db_chunk_info(
        NodeConfig(network_magic=2, security_param=432)
    ) == cardano_chunk_info(432)
