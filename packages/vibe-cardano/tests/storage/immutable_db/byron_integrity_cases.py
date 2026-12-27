"""The ChainDB directories cardano-node 11.2.4 opens to decide Byron
``nodeCheckIntegrity`` on the storage path (M7.2.7b), shared by the capture
(``capture_byron_node_integrity.py``) and the test
(``test_byron_node_integrity.py``).

Every case is a database directory built from the Haskell-written preprod
Byron chunks (:mod:`.byron_corpus`): an ``immutable/`` with some of the four
chunk triples, a ``volatile/`` with at most one ``blocks-0.dat`` (a file of
the same blocks' bytes, which is what ``putBlock`` writes for Byron:
``encodeDiskHfcBlock`` re-emits the block's own bytes, Cardano/Node.hs:159-180),
and the ``protocolMagicId`` marker (``dbMarkerFile``, the decimal network
magic, ouroboros-consensus-diffusion Ouroboros/Consensus/Node/DbMarker.hs:
70-93, 162; checked in the database root). There is no ``clean`` marker
(``cleanShutdownMarkerFile``, Node/Recovery.hs:28-29), so the node opens the
ChainDB with ``ensureValidateAll`` (Node.hs:516-522): ``ValidateAllChunks``
for the ImmutableDB and ``ValidateAll`` for the VolatileDB
(ChainDB/Impl/Args.hs:162-175).

Where the integrity check decides:

* ImmutableDB: ``checkEntries`` (ImmutableDB/Impl/Parser.hs:118-157) keeps a
  block whose CRC equals its secondary entry's without calling the check;
  with no entry or another CRC it calls ``nodeCheckIntegrity``: ``True``
  keeps the block, ``False`` stops the chunk there (``ChunkErrCorrupt``).
* VolatileDB: ``parseBlockFile`` under ``ValidateAll`` calls it on every
  block (VolatileDB/Impl/Parser.hs:98-107); ``False`` truncates the file at
  the block (``BlockCorruptedErr``).

Byron's check (``verifyBlockIntegrity . getByronBlockConfig``,
ouroboros-consensus-cardano Byron/Node.hs:333; Byron/Ledger/Integrity.hs:
22-68) verifies a main block's signature, its header's protocol magic and
its body against the header's proof; an EBB has nothing to verify and is
always ``True``. The mutations aim at exactly those: the CRC alone (the
block is intact), a signature byte, the unsigned protocol magic, a body
byte the header's proof covers (``blockMatchesHeader``), an EBB header
byte. Offsets come from Haskell's secondary index and ``cbor2``
(no code under test).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import cbor2

from .byron_corpus import CHUNKS, entries, fixture_files, name, spans

PREPROD_NETWORK_MAGIC = 1
"""The preprod ``protocolMagic`` (byron-genesis.json ``protocolConsts``)."""

VOLATILE_FILE = "blocks-0.dat"
"""``filePath 0`` (VolatileDB/Impl/Util.hs: ``"blocks-" <> show n <> ".dat"``)."""


def _bump(data: bytes, offset: int) -> bytes:
    """``Corrupt``: add 1 to one byte (Test/Ouroboros/Storage/TestBlock.hs:913-944)."""
    return data[:offset] + bytes([(data[offset] + 1) % 256]) + data[offset + 1 :]


def block_bytes(files: dict[str, bytes], chunk: int, i: int) -> bytes:
    start, end = spans(chunk)[i]
    return files[name(chunk, "chunk")][start:end]


def _header(chunk: int, i: int) -> tuple[int, bytes]:
    """The chunk offset and bytes of block ``i``'s header (secondary entry)."""
    start, _end = spans(chunk)[i]
    e = entries(chunk)[i]
    h = start + e.header_offset
    return h, fixture_files()[name(chunk, "chunk")][h : h + e.header_size]


def signature_offset(chunk: int, i: int) -> int:
    """The chunk offset of the middle byte of main block ``i``'s block
    signature: ``consensusData`` is the header's fourth item, its fourth item
    the ``BlockSignature`` ``[2, [certificate, signature]]``, the signature a
    64-byte string (cardano-ledger eras/byron/ledger/impl/src/Cardano/Chain/
    Block/Header.hs ``decCBORAHeader``, Block/Signature.hs).
    """
    h, header = _header(chunk, i)
    sig = cbor2.loads(header)[3][3][1][1]
    assert isinstance(sig, bytes) and len(sig) == 64
    at = header.find(b"\x58\x40" + sig)
    assert at > 0 and header.find(b"\x58\x40" + sig, at + 1) == -1
    return h + at + 2 + 32


def protocol_magic_offset(chunk: int, i: int) -> int:
    """The chunk offset of main block ``i``'s ``headerProtocolMagicId``, the
    header's first item (``0x85`` then the magic, ``0x01`` on preprod), the
    one header field the signature does not cover.
    """
    h, header = _header(chunk, i)
    assert header[0] == 0x85 and header[1] == PREPROD_NETWORK_MAGIC
    return h + 1


def update_signature_offset(chunk: int, i: int) -> int:
    """The chunk offset of the middle byte of the update proposal's
    signature in main block ``i``'s body (the body's fourth item is the
    update payload ``[[proposal], votes]``; a proposal's seventh item its
    64-byte ``upSignature``, cardano-ledger Cardano/Chain/Update/Proposal.hs
    ``decCBOR``). Preprod's Byron blocks carry no transactions; chunk 0
    block 2 carries this proposal. The block still decodes and its header
    (hence its signature and hash) is untouched, but the header's
    ``proofUpdate`` no longer equals the payload's hash
    (``validateHeaderMatchesBody``, cardano-ledger
    Cardano/Chain/Block/Validation.hs:307-328), so ``blockMatchesHeader``
    fails (Byron/Ledger/Integrity.hs:63-68).
    """
    start, end = spans(chunk)[i]
    block = fixture_files()[name(chunk, "chunk")][start:end]
    tag, blk = cbor2.loads(block)
    assert tag == 1
    sig = blk[1][3][0][0][6]
    assert isinstance(sig, bytes) and len(sig) == 64
    at = block.find(b"\x58\x40" + sig)
    assert at > 0 and block.find(b"\x58\x40" + sig, at + 1) == -1
    assert at > entries(chunk)[i].header_offset + entries(chunk)[i].header_size
    return start + at + 2 + 32


def ebb_prev_hash_offset() -> int:
    """The chunk offset of a byte of the genesis EBB's previous hash (its
    header's second item, 32 bytes): the EBB still decodes, its header hash
    changes, so the block after it no longer lines up with it.
    """
    h, header = _header(0, 0)
    hdr = cbor2.loads(header)
    at = header.find(b"\x58\x20" + hdr[1])
    assert at > 0
    return h + at + 2 + 16


def bump_crc(files: dict[str, bytes], chunk: int, i: int) -> dict[str, bytes]:
    """Add 1 to the CRC Haskell recorded for block ``i`` of ``chunk`` (the
    secondary entry's ``checksum``, bytes 12-15 of the 56-byte entry,
    Secondary.hs ``Entry``); the block is untouched.
    """
    out = dict(files)
    key = name(chunk, "secondary")
    sec = out[key]
    at = 56 * i + 12
    crc = (int.from_bytes(sec[at : at + 4]) + 1) % (1 << 32)
    out[key] = sec[:at] + crc.to_bytes(4) + sec[at + 4 :]
    return out


def bump_chunk(files: dict[str, bytes], chunk: int, offset: int) -> dict[str, bytes]:
    out = dict(files)
    key = name(chunk, "chunk")
    out[key] = _bump(out[key], offset)
    return out


@dataclass(frozen=True, slots=True)
class Case:
    """One database: ``immutable`` and ``volatile`` file names to bytes."""

    id: str
    description: str
    immutable: dict[str, bytes]
    volatile: dict[str, bytes]


def _imm(chunks: tuple[int, ...], edit: Callable[[dict[str, bytes]], dict[str, bytes]] | None):
    base = {k: v for k, v in fixture_files().items() if int(k[:5]) in chunks}
    return base if edit is None else edit(base)


def _vol(chunk: int, edit: Callable[[bytes], bytes] | None = None) -> dict[str, bytes]:
    data = fixture_files()[name(chunk, "chunk")]
    return {VOLATILE_FILE: data if edit is None else edit(data)}


def cases() -> list[Case]:
    """Every case, in capture order."""
    sig_02, sig_27 = signature_offset(0, 2), signature_offset(2, 7)
    magic_01 = protocol_magic_offset(0, 1)
    body_02 = update_signature_offset(0, 2)
    ebb_prev = ebb_prev_hash_offset()
    # The VolatileDB file is chunk 3's bytes, so chunk offsets are file offsets.
    vol_sig_35 = signature_offset(3, 5)
    vol_magic_32 = protocol_magic_offset(3, 2)
    return [
        Case("imm-untouched", "the four chunks as Haskell wrote them", _imm(CHUNKS, None), {}),
        Case(
            "imm-no-secondary",
            "every .secondary removed: all 46 blocks go through the integrity check",
            _imm(CHUNKS, lambda f: {k: v for k, v in f.items() if not k.endswith(".secondary")}),
            {},
        ),
        Case(
            "imm-crc-ebb",
            "the genesis EBB's recorded CRC changed, the block intact",
            _imm(CHUNKS, lambda f: bump_crc(f, 0, 0)),
            {},
        ),
        Case(
            "imm-crc-0-2",
            "the recorded CRC of chunk 0 block 2 (with transactions) changed",
            _imm(CHUNKS, lambda f: bump_crc(f, 0, 2)),
            {},
        ),
        Case(
            "imm-crc-3-10",
            "the recorded CRC of the last block (chunk 3 block 10) changed",
            _imm(CHUNKS, lambda f: bump_crc(f, 3, 10)),
            {},
        ),
        Case(
            "imm-sig-0-2",
            "a byte of chunk 0 block 2's block signature bumped",
            _imm(CHUNKS, lambda f: bump_chunk(f, 0, sig_02)),
            {},
        ),
        Case(
            "imm-sig-2-7",
            "a byte of chunk 2 block 7's block signature bumped",
            _imm(CHUNKS, lambda f: bump_chunk(f, 2, sig_27)),
            {},
        ),
        Case(
            "imm-magic-0-1",
            "chunk 0 block 1's header protocol magic bumped (1 to 2)",
            _imm(CHUNKS, lambda f: bump_chunk(f, 0, magic_01)),
            {},
        ),
        Case(
            "imm-body-0-2",
            "a byte of chunk 0 block 2's update-proposal signature bumped (body only)",
            _imm(CHUNKS, lambda f: bump_chunk(f, 0, body_02)),
            {},
        ),
        Case(
            "imm-ebb-prev-hash",
            "a byte of the genesis EBB's previous hash bumped",
            _imm(CHUNKS, lambda f: bump_chunk(f, 0, ebb_prev)),
            {},
        ),
        Case(
            "vol-chunk0",
            "an empty ImmutableDB; chunk 0's 11 blocks (the EBB first) in the VolatileDB",
            {},
            _vol(0),
        ),
        Case(
            "vol-chunk3",
            "chunks 0-2 immutable; chunk 3's 11 blocks in the VolatileDB",
            _imm((0, 1, 2), None),
            _vol(3),
        ),
        Case(
            "vol-sig-3-5",
            "as vol-chunk3, a byte of block 5's block signature bumped",
            _imm((0, 1, 2), None),
            _vol(3, lambda d: _bump(d, vol_sig_35)),
        ),
        Case(
            "vol-magic-3-2",
            "as vol-chunk3, block 2's header protocol magic bumped (1 to 2)",
            _imm((0, 1, 2), None),
            _vol(3, lambda d: _bump(d, vol_magic_32)),
        ),
    ]
