"""CDDL encode lane, consensus, ledger and disk: vibe's bytes match the CDDL.

Haskell counterparts:

* ``goldenTest_SerialiseNodeToNode`` checks the Block, Header, GenTx and
  GenTxId encodings against the consensus node-to-node CDDLs with cuddle
  (ouroboros-consensus src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs:311-349,
  rules from ouroboros-consensus-cardano test/cardano-test/Test/Consensus/Cardano/Golden.hs:28-34).
  Here vibe decodes each Haskell golden with its contract decoder and
  re-encodes it; the re-encoding must satisfy the same rule.
* ``conway.cddl``: a vibe-encoded Conway tx is a ``transaction``.
* The disk CDDLs (ouroboros-consensus-cardano/cddl/disk): a chunk file
  written by vibe's ImmutableDB (``appendBlock``, ImmutableDB/Impl.hs:498-623)
  is a ``chunkFile``, each block in it a ``cardanoBlock``; vibe's
  ``encodeDiskExtLedgerState`` and the snapshot state file
  (``ledgerStateSnapshot = [1, extLedgerState]``, cddl/disk/ledger/stateFile.cddl)
  satisfy theirs. No Haskell test checks the disk CDDLs.

Where the vibe codec is still a contract stub (``NotImplementedError``) the
case is a registered divergence owned by the module that implements it; it
XPASSes, and the owner deletes the entry, once the codec lands.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cddl_helpers import (
    DISK_GOLDEN,
    IMM_FIXTURES,
    LEDGER_ERAS,
    N2N_GOLDEN,
    N2N_SPECS,
    as_bstr,
    cbor_items,
    goldens,
    has_chunked_bytes,
)

from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, MAX_VERSION, decode_full_decoder
from vibe.cardano.consensus.ledger import extended
from vibe.cardano.ledger.eras.conway import tx as conway_tx
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.serialization import cardano_block, gentx
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.fs.api import AllowExisting, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.impl import DEFAULT_CACHE_CONFIG, ImmutableDBImpl
from vibe.cardano.storage.immutable_db.index import cached_index
from vibe.cardano.storage.immutable_db.state import DbOpen, ImmutableDBEnv, mk_open_state
from vibe.tools.oracle.cddl import CddlOracle

pytestmark = pytest.mark.oracle


def _decode(decoder: Callable[[Any], Any], data: bytes, label: str) -> Any:
    return decode_full_decoder(MAX_VERSION, label, decoder, data)


def _block(data: bytes) -> bytes:
    return cardano_block.encode_n2n_block(_decode(cardano_block.decode_n2n_block, data, "Block"))


def _header(data: bytes) -> bytes:
    era, header = _decode(cardano_block.decode_n2n_header, data, "Header")
    return cardano_block.encode_n2n_header(era, header)


def _gentx(data: bytes) -> bytes:
    return gentx.encode_gentx(_decode(gentx.decode_gentx, data, "GenTx"))


def _gentxid(data: bytes) -> bytes:
    return gentx.encode_gentxid(_decode(gentx.decode_gentxid, data, "GenTxId"))


ROUND_TRIP = {"Block": _block, "Header": _header, "GenTx": _gentx, "GenTxId": _gentxid}
N2N_CASES = [(kind, path) for kind, path in goldens(N2N_GOLDEN, N2N_SPECS)]


@pytest.mark.parametrize(
    ("kind", "path"), N2N_CASES, ids=[f"{N2N_GOLDEN.name}/{p.name}" for _, p in N2N_CASES]
)
def test_vibe_n2n_encoding_validates(cddl: CddlOracle, kind: str, path: Path) -> None:
    """Vibe's re-encoding of a node-to-node golden satisfies the consensus CDDL."""
    spec, rule = N2N_SPECS[kind]
    data = ROUND_TRIP[kind](path.read_bytes())
    v = cddl.check(spec, data, rule)
    assert v.valid, v.message[:1500]


def test_vibe_conway_tx_validates(cddl: CddlOracle) -> None:
    """Vibe's re-encoding of the ledger's Conway ``tx.cbor`` golden is a ``transaction``."""
    golden = (LEDGER_ERAS / "conway/impl/golden/tx.cbor").read_bytes()
    # The ledger decodes a Conway tx at eraProtVerLow (9), as cborAnnGoldenSpec does.
    tx = decode_full_decoder(
        ERA_PROT_VER_LOW["Conway"], "ConwayTx", conway_tx.decode_conway_tx, golden
    )
    v = cddl.check("ledger/conway", tx.to_cbor(), "transaction")
    assert v.valid, v.message[:1500]


# ---------------------------------------------------------------------------
# Disk: a chunk file written by vibe's ImmutableDB
# ---------------------------------------------------------------------------

#: The fixture's security parameter (preview, k = 432).
PREVIEW_CHUNK_INFO = cardano_chunk_info(432)


def _open_db_at(db_dir: Path, chunk: int, tip: object) -> ImmutableDBImpl[Any, Any]:
    """An ImmutableDB writing ``chunk`` with ``tip``: the state ``openDB``
    leaves after validation (``validateAndReopen``,
    ImmutableDB/Impl/Validation.hs:96-123; ``mkOpenState ... MustBeNew``).
    """
    fs = io_has_fs(MountPoint(str(db_dir)))
    index = cached_index(fs, None, DEFAULT_CACHE_CONFIG, PREVIEW_CHUNK_INFO, chunk)
    ost = mk_open_state(fs, index, chunk, tip, AllowExisting.MUST_BE_NEW)
    env = ImmutableDBEnv(
        has_fs=fs,
        internal_state=DbOpen(ost),
        check_integrity=lambda _b: True,
        chunk_info=PREVIEW_CHUNK_INFO,
        tracer=None,
        cache_config=DEFAULT_CACHE_CONFIG,
        codec_config=CardanoImmutableCodec(),
    )
    return ImmutableDBImpl(env)


#: The fixture's first chunk of each era run: Byron (from an empty DB) and
#: Conway (from a DB whose tip is the first block's predecessor, as the
#: ImmutableDB append tests do).
WRITE_CHUNKS = (0, 30380)


@pytest.mark.parametrize("chunk", WRITE_CHUNKS, ids=lambda c: f"{c:05d}.chunk")
def test_vibe_written_chunk_validates(cddl: CddlOracle, tmp_path: Path, chunk: int) -> None:
    """Append the preview blocks of one chunk through vibe's ImmutableDB
    (``append_block``); the chunk file it writes is a ``chunkFile`` and each
    block a ``cardanoBlock``, except blocks with chunked Plutus bytes, which
    the CDDL cannot express (``cddl_helpers.has_chunked_bytes``).
    """
    raws = cbor_items((IMM_FIXTURES / f"{chunk:05d}.chunk").read_bytes())
    blocks = [decode_cardano_disk_block(raw) for raw in raws]
    if chunk == 0:
        db = _open_db_at(tmp_path, 0, ORIGIN)
    else:
        first = blocks[0].header
        prev = Tip(
            slot_no=chunk * PREVIEW_CHUNK_INFO.chunk_size.num_regular_blocks - 1,
            is_ebb=False,
            block_no=first.block_no - 1,
            hash=first.prev_hash.hash,  # type: ignore[union-attr]
        )
        db = _open_db_at(tmp_path, chunk - 1, prev)
    for blk in blocks:
        db.append_block(blk)
    written = cbor_items((tmp_path / f"{chunk:05d}.chunk").read_bytes())
    assert len(written) == len(raws)
    rejected = {
        i
        for i, b in enumerate(written)
        if not cddl.check("consensus/disk-chunk", b, "block.cardanoBlock").valid
    }
    chunked = {i for i, b in enumerate(written) if has_chunked_bytes(b)}
    assert rejected == chunked, f"rejected {sorted(rejected)}, chunked-bytes {sorted(chunked)}"
    rest = b"".join(b for i, b in enumerate(written) if i not in chunked)
    v = cddl.check("consensus/disk-chunk", as_bstr(rest), "chunkFile")
    assert v.valid, v.message[:1500]


DISK_BLOCKS = [p for _, p in goldens(DISK_GOLDEN, {"Block": ("", "")})]


@pytest.mark.parametrize("path", DISK_BLOCKS, ids=lambda p: f"disk/{p.name}")
def test_vibe_disk_block_encoding_validates(cddl: CddlOracle, path: Path) -> None:
    """Vibe's ``encodeDisk`` of a disk Block golden (every era) is a ``cardanoBlock``."""
    blk = _decode(cardano_block.decode_disk_block, path.read_bytes(), "Block")
    v = cddl.check(
        "consensus/disk-chunk", cardano_block.encode_disk_block(blk), "block.cardanoBlock"
    )
    assert v.valid, v.message[:1500]


# ---------------------------------------------------------------------------
# Disk: ledger state snapshots
# ---------------------------------------------------------------------------

EXT_STATES = [p for _, p in goldens(DISK_GOLDEN, {"ExtLedgerState": ("", "")})]


@pytest.mark.parametrize("path", EXT_STATES, ids=lambda p: f"disk/{p.name}")
def test_vibe_ext_ledger_state_validates(cddl: CddlOracle, path: Path) -> None:
    """Vibe's ``encodeDiskExtLedgerState`` of the golden is an ``extLedgerState``."""
    st = extended.decode_disk_ext_ledger_state(None, path.read_bytes())
    data = extended.encode_disk_ext_ledger_state(None, st)
    v = cddl.check("consensus/disk-state-file", data, "extLedgerState")
    assert v.valid, v.message[:1500]


def test_vibe_snapshot_state_file_validates(cddl: CddlOracle, tmp_path: Path) -> None:
    """A ledger snapshot ``state`` file vibe writes is a ``ledgerStateSnapshot``.

    Haskell writes ``[1, extLedgerState]``: ``writeExtLedgerState`` encodes
    with ``encodeL = encodeVersion snapshotEncodingVersion1 . encodeLedger``
    (ouroboros-consensus src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:401-414, 463-469).
    vibe's writer (``storage.ledger_db.snapshots.write_ext_ledger_state``, m7.6.4a)
    writes each disk ``ExtLedgerState`` golden through the opaque codec (its
    items as Haskell's bytes; the typed ``ExtLedgerState`` codec is m7.3.14's).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.storage.fs.api import mk_fs_path
    from vibe.cardano.storage.ledger_db import snapshots

    fs = io_has_fs(MountPoint(str(tmp_path)))
    codec = snapshots.opaque_codec(lambda _st: None)
    for path in EXT_STATES:
        golden = path.read_bytes()
        st = codec.decode_ext_ledger_state(VersionedDecoder(golden, Version(2)))
        snapshots.write_ext_ledger_state(fs, codec, mk_fs_path([path.name]), st)
        data = (tmp_path / path.name).read_bytes()
        assert data == b"\x82\x01" + golden
        v = cddl.check("consensus/disk-state-file", data, "ledgerStateSnapshot")
        assert v.valid, f"{path.name}: {v.message[:1500]}"
