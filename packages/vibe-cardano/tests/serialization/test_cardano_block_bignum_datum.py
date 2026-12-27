"""Era blocks whose Plutus data hold a bignum over indefinite byte chunks (m7.1.12c, m7.1.7).

plutus-core's ``encodeInteger`` writes an integer of more than 64 bytes as
``c2 5f 58 40 ... ff`` (tag 2 over an indefinite byte string of 64-byte
chunks). cborg's ``decodeTerm`` refuses that bignum; the typed decoders the
node runs on a block (plutus-core ``decodeData`` inside the era's ``Annotator``
decoders) accept it. So nothing on a block path may judge such bytes with
``decodeTerm`` rules (vibe's ``skip_term``).

Evidence, all produced by Haskell (cardano-node 11.2.4 pins):

* ``../ledger/golden/chunked_bignum/preview-01850-126.block.cbor``: the preview Babbage block at slot
  7995211 (hash ``89340fd7...``), copied byte for byte out of a Haskell-written
  ImmutableDB (chunk 01850, offset 747928, 4476 bytes). Its second transaction's
  redeemers hold two such bignums (block bytes 1830 and 2097).
* ``golden/bignum_datum_block.oracle.jsonl``: the pinned 11.2.4 ledger oracle's
  verdict (``decodeDiskHfcBlock``, its era index, the header hash from the
  original bytes, and the bytes Haskell writes back, ``encodeDiskHfcBlock``
  with ``encodeShelleyBlock = toEraCBOR @era``) on that block, on a copy with
  an indefinite (``0x9f``) era list head, on a synthetic variant whose second
  transaction also carries such a bignum in a witness datum (witness key 4),
  on its indefinite-headed copy, on prefixes of the real block and its
  indefinite copy (truncations), and on prefixes of a copy whose metadata
  text is invalid UTF-8 (a cut past that text fails at the text).

Haskell, paths under ``vendor/``:

* ``encodeDiskHfcBlock`` / ``decodeDiskHfcBlock``
  (ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:159-207);
* ``encodeShelleyBlock = toEraCBOR @era``
  (ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:314-318):
  ``encodeListLen 5 <> encCBOR h <> encCBORGroup txns`` from the memoised
  parts (cardano-ledger eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Block.hs:30-32
  in shape), so an indefinite era list head is written back definite and the
  items byte for byte.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, Version
from vibe.cardano.serialization import cardano_block as cb

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

HERE = Path(__file__).parent
BLOCK = HERE.parent / "ledger" / "golden" / "chunked_bignum" / "preview-01850-126.block.cbor"
GOLDEN = HERE / "golden" / "bignum_datum_block.oracle.jsonl"
META = GOLDEN.with_name("bignum_datum_block.oracle.meta.json")

#: The block's header hash (its ImmutableDB secondary-index ``headerHash``).
HEADER_HASH = "89340fd7f80d2224b020495a8f34c88985e196e9a34159832c8c110de4d5a416"

#: A Plutus datum ``Constr 0 [I n]`` with ``n`` 65 bytes long, as plutus-core's
#: ``encodeInteger`` writes it: ``c2 5f (58 40 <64 bytes>) (41 <1 byte>) ff``.
BIG_DATUM = bytes.fromhex("d8799fc25f5840") + bytes(range(1, 65)) + bytes.fromhex("4101ffff")


def _real() -> bytes:
    return BLOCK.read_bytes()


def _indefinite(disk: bytes) -> bytes:
    """``[tag, era_block]`` with the era block's definite 5-item list head made ``0x9f ... ff``."""
    assert disk[0] == 0x82 and disk[2] == 0x85, disk[:3].hex()
    return disk[:2] + b"\x9f" + disk[3:] + b"\xff"


def _synthetic() -> bytes:
    """The real block with a witness datum (key 4) holding :data:`BIG_DATUM` in its second tx.

    The second transaction's witness set is ``{0: vkeys, 5: redeemers, 6:
    PlutusV2 scripts}`` at block bytes 1718..2376; the datum set ``4: [datum]``
    goes in after the vkey witnesses (key order kept). The header's body hash
    and size no longer match (no decoder checks them; the ledger does).
    """
    real = _real()
    assert real[1718] == 0xA3 and real[1822] == 0x05
    return real[:1718] + b"\xa4" + real[1719:1822] + b"\x04\x81" + BIG_DATUM + real[1822:]


BLOCKS = {
    "real": _real,
    "real_indef": lambda: _indefinite(_real()),
    "syn": _synthetic,
    "syn_indef": lambda: _indefinite(_synthetic()),
}

#: Where the real block is cut: every length around its header, its segment
#: starts, both bignums and its end, and a stride through the rest.
_CUTS = sorted(
    set(range(0, 12))
    | set(range(855, 870))
    | set(range(1608, 1625))
    | set(range(1820, 1912))
    | set(range(2090, 2110))
    | set(range(4340, 4478))
    | set(range(0, 4478, 53))
)


def _bad_utf8() -> bytes:
    """The real block with its second metadata text (``64 f0 9f 91 8b`` at 4368) made invalid UTF-8.

    Haskell refuses the whole block (``DeserialiseFailure 4368 "invalid
    UTF8"``, cborg ``decodeString``); the envelope-only decode accepts it, by
    design (it judges no era payload). Only its cuts are rows.
    """
    real = _real()
    assert real[4368:4371] == bytes.fromhex("64f09f")
    return real[:4370] + b"\xff" + real[4371:]


#: Where the invalid-UTF-8 copy is cut: before, inside and after the bad text,
#: all inside the auxiliary data. A cut past the bad text fails at the text
#: (``invalid UTF8``), not at the cut, because cborg's decoder stops at the
#: first token it cannot take.
_UTF8_CUTS = (4368, 4369, 4370, 4372, 4373, 4374, 4380, 4400, 4440, 4470)


def cases() -> Iterator[tuple[str, bytes]]:
    """``(id, bytes)`` of every row the oracle judged: each whole block, then the cuts."""
    for name, make in BLOCKS.items():
        yield name, make()
    for name in ("real", "real_indef"):
        data = BLOCKS[name]()
        for n in _CUTS:
            if n < len(data):
                yield f"{name}/cut{n}", data[:n]
    bad = _bad_utf8()
    for n in _UTF8_CUTS:
        yield f"bad_utf8/cut{n}", bad[:n]


def ask(oracle, row_id: str, data: bytes) -> dict:  # type: ignore[no-untyped-def]
    """The oracle's verdict on ``data`` as a disk block, with Haskell's re-encode when accepted.

    The re-encode is the ledger ``block`` kind of the era block (``serialize'
    eraProtVerLow``, the encoder ``encodeShelleyBlock`` uses) behind the
    ``prependTag`` prefix (as ``vibe.tools.oracle.envelope_vectors`` records it).
    """
    a = oracle.decode_detailed("disk-block", data)
    row: dict = {"id": row_id, "ok": a.ok, "error": None if a.ok else a.error}
    if a.ok:
        row["era_index"] = a.era_index
        row["hash"] = a.hash.hex()
        b = oracle.decode_detailed("block", data[2:], era="babbage")
        assert b.ok and b.canonical_reencode is not None, b.error
        row["reencode_sha256"] = hashlib.sha256(data[:2] + b.canonical_reencode).hexdigest()
    return row


ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
_DATA = dict(cases())


def test_rows_cover_the_cases() -> None:
    assert [r["id"] for r in ROWS] == list(_DATA)


def test_fixture_is_the_immutable_db_block() -> None:
    data = _real()
    assert len(data) == 4476
    assert data[1830:1834] == bytes.fromhex("c25f5840")  # the first bignum, in a redeemer
    blk = cb.decode_disk_block_bytes(data)
    offset, size = cb.binary_block_info(blk)
    assert (offset, size) == (3, 858)
    assert hashlib.blake2b(data[offset : offset + size], digest_size=32).hexdigest() == HEADER_HASH


@pytest.fixture(scope="module")
def strict_decoders() -> None:
    """The Shelley-based era block decoders, as the VolatileDB codec installs them (idempotent)."""
    from vibe.cardano.ledger.eras.block import register_block_decoders

    register_block_decoders()


def _verdict(dec, data: bytes) -> tuple[bool, object]:  # type: ignore[no-untyped-def]
    try:
        return True, dec(data)
    except DecoderErrorDeserialiseFailure as e:
        return False, f'DeserialiseFailure {e.offset} "{e.message}"'


def _lazy(data: bytes) -> cb.CardanoBlock:
    return cb.decode_disk_block_bytes(data)


def _strict(data: bytes) -> cb.CardanoBlock:
    return decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, data)[0]


def _check(row: dict, dec) -> None:  # type: ignore[no-untyped-def]
    data = _DATA[row["id"]]
    ok, got = _verdict(dec, data)
    if not row["ok"]:
        assert not ok, f"vibe accepts, Haskell: {row['error']}"
        assert got == row["error"]
        return
    assert ok, f"vibe: {got}, Haskell accepts"
    assert isinstance(got, cb.CardanoBlock)
    assert got.era_index == row["era_index"]
    offset, size = cb.binary_block_info(got)
    assert hashlib.blake2b(data[offset : offset + size], digest_size=32).hexdigest() == row["hash"]
    written = cb.encode_disk_block(got)
    assert hashlib.sha256(written).hexdigest() == row["reencode_sha256"]


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_envelope_verdict_is_haskells(row: dict) -> None:
    """The envelope codec (``decode_disk_block``): Haskell's verdict, offset, hash and re-encode."""
    _check(row, _lazy)


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_strict_verdict_is_haskells(row: dict, strict_decoders: None) -> None:
    """``decode_disk_block_strict`` with the Babbage decoder, then ``encode_disk_block``."""
    _check(row, _strict)


@pytest.mark.parametrize("name", list(BLOCKS))
def test_indefinite_head_is_written_canonical(name: str, strict_decoders: None) -> None:
    """``encodeDisk`` of a received block writes the definite head over the same items."""
    data = BLOCKS[name]()
    canonical = BLOCKS[name.removesuffix("_indef")]()
    assert cb.encode_disk_block(_strict(data)) == canonical


@pytest.mark.parametrize("name", list(BLOCKS))
def test_volatile_db_codec_round_trip(name: str) -> None:
    """The VolatileDB put path (``HardForkVolatileCodec.encode_disk``) stores the canonical block."""
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

    codec = HardForkVolatileCodec()
    data = BLOCKS[name]()
    canonical = BLOCKS[name.removesuffix("_indef")]()
    stored = codec.encode_disk(codec.decode_disk(data))
    assert stored == canonical
    assert codec.encode_disk(codec.decode_disk(stored)) == canonical


@pytest.mark.parametrize("name", ["real", "real_indef"])
def test_body_hash_is_the_headers(name: str, strict_decoders: None) -> None:
    """The decoded body of the real block hashes to the body hash its header commits to."""
    from vibe.cardano.ledger.eras.block import block_body_hash_block_header, hash_block_body

    blk, value = decode_full(
        Version(0), "CardanoBlock", cb.decode_disk_block_strict, BLOCKS[name]()
    )
    assert hash_block_body(value.block_body) == block_body_hash_block_header(value)


@pytest.mark.oracle
def test_oracle_still_gives_the_frozen_rows() -> None:
    """The live pinned oracle gives every frozen verdict (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    meta = json.loads(META.read_text())
    image = meta["image"]
    if not image_available(image) or not is_pinned(image_id(image)):
        pytest.skip(f"pinned ledger oracle image {image} is not available")
    assert image_id(image) == meta["image_id"]
    with SubprocessLedgerOracle(image=image) as oracle:
        assert [ask(oracle, i, b) for i, b in cases()] == ROWS
