"""Reverse oracle and corruption differential against cardano-node 11.2.4.

These tests run the Haskell node from the oracle image
(:class:`vibe.tools.oracle.haskell_node.HaskellNodeOnDb`) on a preview
database directory whose ``volatile/`` vibe-node wrote or damaged, then
stop it with ``SIGTERM`` and compare the files. Every directory gets the
preview ``protocolMagicId`` marker first: without it the node refuses a
non-empty database directory (``NoDbMarkerAndNotEmpty``, ``checkDbMarker``,
ouroboros-consensus-diffusion ``Ouroboros/Consensus/Node/DbMarker.hs:73-92``).

* **reverse oracle, open only** (``test_haskell_node_opens_our_volatile_db``):
  the node opens our ``blocks-0.dat`` (the fixture's blocks re-put by
  :mod:`vibe.cardano.storage.volatile_db`) next to an empty ``immutable/``
  without truncating it: the file is byte-identical afterwards and the log
  has no VolatileDB ``Truncate`` event. This is narrower than the brief's
  reverse oracle: with no immutable chain the blocks do not connect to the
  tip, so it checks that the node parses and keeps our file, not that it
  selects the blocks.
* **reverse oracle, tip** (``test_haskell_node_tip_includes_our_blocks``):
  the brief's check. Our ``volatile/`` replaces the one of a copy of the
  Haskell preview database the fixture was taken from (``immutable/`` and
  ``ledger/`` of the same moment, named by ``VIBE_VOLDB_ORACLE_PREVIEW_DB``);
  ``cardano-cli query tip`` must report the highest of our blocks.
* **corruption differential** (``DropLastBytes`` and ``Corrupt`` on the last
  file): the node and :func:`vibe.cardano.storage.volatile_db.impl.open_db`
  each open a copy of the same damaged directory; the resulting files must be
  byte-identical.

A new database has no ``clean`` marker, so the node opens the VolatileDB
with ``ValidateAll`` (``maybeValidateAll``, ouroboros-consensus-diffusion
``Ouroboros/Consensus/Node.hs:516-522``), and so does ours: ``VALIDATE_ALL``
with the Cardano ``nodeCheckIntegrity``
(:func:`~vibe.cardano.storage.volatile_db.cardano_codec.cardano_check_integrity`,
m7.2.6b). Besides blocks made undecodable, two cases only that check
catches: a flipped KES-signature byte in block 386 and block 502's header
over block 503's body (the bodies of blocks 500 and 501 have the same hash).

They need a Linux host with the oracle image and are skipped elsewhere. They
have not been run yet; until they are, the byte-golden and crash-cut tests
are verified against Haskell-written bytes and Haskell's parser rules only.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from vibe.cardano.storage.volatile_db.cardano_codec import (
    cardano_check_integrity,
    decode_cardano_disk_block,
)
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.tools.oracle.haskell_node import HaskellNodeOnDb, haskell_node_skip_reason
from vibe.tools.oracle.types import QueryTipOutput

from .fixture import fixture_bytes, independent_blocks, open_dir

PREVIEW_CONFIG = (
    Path(__file__).resolve().parents[5] / "infra/preview-deploy/haskell-preview/config"
)
HASKELL_NODE_SKIP = haskell_node_skip_reason()
PREVIEW_MAGIC = 2
"""``networkMagic`` of the preview Shelley genesis."""

PREVIEW_DB_ENV = "VIBE_VOLDB_ORACLE_PREVIEW_DB"
PREVIEW_DB = os.environ.get(PREVIEW_DB_ENV)

DATA = fixture_bytes()
EXPECTED, _ = independent_blocks(DATA)

pytestmark = [
    pytest.mark.oracle,
    pytest.mark.skipif(HASKELL_NODE_SKIP is not None, reason=HASKELL_NODE_SKIP or ""),
]


def volatile_files(db: Path) -> dict[str, bytes]:
    """Every file of ``db/volatile``, by name."""
    vol = db / "volatile"
    return {p.name: p.read_bytes() for p in sorted(vol.iterdir())} if vol.exists() else {}


def write_db_marker(db: Path) -> None:
    """``db/protocolMagicId`` for preview: the decimal network magic
    (``dbMarkerFile``/``dbMarkerContents``, DbMarker.hs:160-173).
    """
    db.mkdir(parents=True, exist_ok=True)
    (db / "protocolMagicId").write_bytes(str(PREVIEW_MAGIC).encode())


def run_haskell_node_on(db: Path, query_tip: bool = False) -> tuple[str, QueryTipOutput | None]:
    """Start cardano-node 11.2.4 on ``db`` until its ChainDB is open, query
    its tip if asked, stop it with ``SIGTERM``; return its log and the tip.
    """
    node = HaskellNodeOnDb(db, PREVIEW_CONFIG)
    try:
        node.start()
        node.wait_ready()
        tip = node.toolbox.query_tip(str(node.socket), PREVIEW_MAGIC) if query_tip else None
        status = node.stop()
        logs = node.logs()
        assert status == 0, logs
        return logs, tip
    finally:
        node.close()


def write_our_volatile(db: Path) -> None:
    """``db/volatile/blocks-0.dat``: the fixture's blocks put by vibe-node."""
    vol = db / "volatile"
    vdb = open_dir(vol)
    for b in EXPECTED:
        vdb.put_block(decode_cardano_disk_block(DATA[b.offset : b.offset + b.size]))
    vdb.close_db()


def test_haskell_node_opens_our_volatile_db(tmp_path: Path) -> None:
    db = tmp_path / "db"
    write_db_marker(db)
    write_our_volatile(db)
    before = volatile_files(db)
    assert before["blocks-0.dat"] == DATA
    logs, _ = run_haskell_node_on(db)
    assert "Truncate" not in logs, logs
    assert volatile_files(db)["blocks-0.dat"] == before["blocks-0.dat"]


@pytest.mark.skipif(
    PREVIEW_DB is None,
    reason=(
        f"needs {PREVIEW_DB_ENV}: a copy of the Haskell 11.2.4 preview database "
        "(protocolMagicId, immutable/, ledger/) taken together with the fixture's "
        "blocks-6.dat, whose immutable/ ends where the fixture's blocks begin; "
        "not produced yet"
    ),
)
def test_haskell_node_tip_includes_our_blocks(tmp_path: Path) -> None:
    """The brief's reverse oracle: next to the matching ``immutable/``, the
    node selects our blocks and ``cardano-cli query tip`` reports the
    highest of them. The copy's own ``volatile/`` is replaced by ours.
    """
    assert PREVIEW_DB is not None
    db = tmp_path / "db"
    shutil.copytree(PREVIEW_DB, db, ignore=shutil.ignore_patterns("volatile", "lock"))
    assert (db / "protocolMagicId").read_bytes() == str(PREVIEW_MAGIC).encode()
    write_our_volatile(db)
    logs, tip = run_haskell_node_on(db, query_tip=True)
    assert tip is not None and tip.hash is not None, logs
    top = max(b.block_no for b in EXPECTED)
    assert tip.block == top, logs
    assert tip.hash in {b.hash for b in EXPECTED if b.block_no == top}, logs


PREVIEW_SLOTS_PER_KES_PERIOD = 129600
"""Preview's ``slotsPerKESPeriod`` (shelley-genesis.json)."""


def _flip_sig(i: int) -> bytes:
    """The last byte of block ``i``'s header (inside its KES signature) flipped."""
    b = EXPECTED[i]
    pos = b.offset + b.header_offset + b.header_size - 1
    return DATA[:pos] + bytes([DATA[pos] ^ 0x01]) + DATA[pos + 1 :]


def _swapped_body(i: int) -> bytes:
    """Block ``i``'s header with block ``i + 1``'s body segments, in place of block ``i``."""
    a, b = EXPECTED[i], EXPECTED[i + 1]
    head = DATA[a.offset + 2 : a.offset + 3]  # the era block's list head
    header = DATA[a.offset + a.header_offset : a.offset + a.header_offset + a.header_size]
    body = DATA[b.offset + b.header_offset + b.header_size : b.offset + b.size]
    block = DATA[a.offset : a.offset + 2] + head + header + body
    return DATA[: a.offset] + block + DATA[a.offset + a.size :]


def _damage_cases() -> dict[str, bytes]:
    last = EXPECTED[-1]
    mid = EXPECTED[500]
    return {
        "drop-last-bytes-1": DATA[:-1],
        "drop-last-bytes-half-block": DATA[: last.offset + last.size // 2],
        "corrupt-block-500-head": DATA[: mid.offset] + b"\xff" + DATA[mid.offset + 1 :],
        "trailing-zero-byte": DATA + b"\x00",
        "flip-sig-block-386": _flip_sig(386),
        "swapped-body-502": _swapped_body(502),
    }


@pytest.mark.parametrize("case", sorted(_damage_cases()))
def test_corruption_differential(tmp_path: Path, case: str) -> None:
    damaged = _damage_cases()[case]
    haskell_db = tmp_path / "haskell" / "db"
    write_db_marker(haskell_db)
    (haskell_db / "volatile").mkdir(parents=True)
    (haskell_db / "volatile" / "blocks-0.dat").write_bytes(damaged)
    ours = tmp_path / "ours" / "volatile"
    shutil.copytree(haskell_db / "volatile", ours)

    run_haskell_node_on(haskell_db)
    open_dir(
        ours,
        check_integrity=cardano_check_integrity(PREVIEW_SLOTS_PER_KES_PERIOD),
        policy=BlockValidationPolicy.VALIDATE_ALL,
    ).close_db()

    assert volatile_files(haskell_db) == {p.name: p.read_bytes() for p in sorted(ours.iterdir())}
