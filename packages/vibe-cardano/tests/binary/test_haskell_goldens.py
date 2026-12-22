"""The token reader on bytes the Haskell node produced (golden files at the 11.2.4 pins).

1. Every CBOR golden shipped by ouroboros-consensus-cardano and cardano-ledger
   (blocks, headers, ledger states, txs, queries, Byron payloads; about 470
   files) decodes in full with ``decode_term`` (cborg ``decodeTerm``). Their
   Haskell golden tests decode each of them, so a rejection here is a vibe
   bug.
2. Re-encoding the decoded ``Term`` the way cborg encodes (shortest heads,
   definite or indefinite containers as read) gives back the golden bytes, so
   every integer, string, float and container shape was read exactly. The one
   exception is real chain data that Haskell did not encode (see
   ``NOT_CBORG_ENCODED``).
3. ``with_slice`` inside ``decode_nested_cbor`` returns the exact transaction
   body bytes: their Blake2b-256 equals the TxId in Haskell's ``GenTxId``
   golden for every Shelley-based era (``txIdTxBody`` hashes the original body
   bytes, vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:672-675).

The goldens are read from the vendored submodules (CI checks them out); a
missing checkout is an error, not a skip.
"""

from __future__ import annotations

import hashlib
import re
import struct
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    Version,
    decode_full_decoder,
    decode_nested_cbor,
)
from vibe.cardano.binary.term import Term, TermKind

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

ROOT = Path(__file__).resolve().parents[4]
CONSENSUS_GOLDEN = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
LEDGER = ROOT / "vendor/cardano-ledger"

# Haskell golden directories holding CBOR (binary, hex text, or Byron's "NN: hex" dumps).
LEDGER_GOLDEN_GLOBS = (
    "eras/*/impl/golden/*.cbor",
    "eras/alonzo/test-suite/golden/*.cbor",
    "libs/cardano-ledger-api/golden/*/cbor/*",
    "libs/cardano-ledger-binary/golden/*.cbor",
    "eras/byron/crypto/golden/*",
    "eras/byron/ledger/impl/golden/cbor/*/*",
)

# Mainnet block from cardano-node issue 4228, decoded by Haskell's own golden test
# (vendor/cardano-ledger/eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:230-250).
# It was not produced by a cborg encoder: it carries the non-canonical bignum
# ``c2 41 00`` at byte 32414, so only decoding (not re-encoding) is checked.
NOT_CBORG_ENCODED = {"eras/alonzo/test-suite/golden/hex-block-node-issue-4228.cbor"}

_BYRON_DUMP = re.compile(rb"^[0-9a-f]{2,}: [0-9a-f]+$")
_HEX = re.compile(rb"^[0-9a-fA-F]+$")


def _load(path: Path) -> bytes | None:
    """The CBOR bytes of a golden file, or None for JSON/text goldens."""
    raw = path.read_bytes()
    text = raw.strip()
    if text[:1] in (b"{", b"[", b'"'):
        return None  # JSON golden
    lines = text.splitlines()
    if lines and all(_BYRON_DUMP.match(line) for line in lines):
        return bytes.fromhex(b"".join(line.split(b": ", 1)[1] for line in lines).decode())
    if text and _HEX.match(text) and len(text) % 2 == 0:
        return bytes.fromhex(text.decode())
    if text.isdigit():
        return None  # plain-number golden (Byron ProtocolMagic JSON)
    return raw


def _golden_files() -> list[tuple[str, bytes]]:
    for required in (CONSENSUS_GOLDEN, LEDGER / "libs/cardano-ledger-binary"):
        if not required.is_dir():
            raise AssertionError(
                f"{required} is missing: run `git submodule update --init` "
                "(see packages/vibe-cardano/CONVENTIONS.md)"
            )
    found: list[tuple[str, bytes]] = []
    for p in sorted(CONSENSUS_GOLDEN.rglob("*")):
        if p.is_file():
            found.append((str(p.relative_to(CONSENSUS_GOLDEN.parent)), p.read_bytes()))
    for pattern in LEDGER_GOLDEN_GLOBS:
        for p in sorted(LEDGER.glob(pattern)):
            if p.is_file() and (data := _load(p)) is not None:
                found.append((str(p.relative_to(LEDGER)), data))
    return found


GOLDENS = _golden_files()


def _term(data: bytes) -> Term:
    return decode_full_decoder(Version(9), "golden", lambda d: d.decode_term(), data)


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([major << 5 | ai]) + n.to_bytes(width, "big")
    raise ValueError(n)


def _encode_term(t: Term, out: bytearray) -> None:
    """Encode like cborg's ``encodeTerm`` for the shapes ``decode_term`` returns (test oracle helper)."""
    stack: list[Term | bytes] = [t]
    while stack:
        item = stack.pop()
        if isinstance(item, bytes):
            out += item
            continue
        k, v = item.kind, item.value
        if k is TermKind.INT or k is TermKind.INTEGER:
            assert isinstance(v, int)
            if 0 <= v < 2**64:
                out += _head(0, v)
            elif -(2**64) <= v < 0:
                out += _head(1, -1 - v)
            else:
                n = v if v >= 0 else -1 - v
                b = n.to_bytes((n.bit_length() + 7) // 8, "big")
                out += bytes([0xC2 if v >= 0 else 0xC3]) + _head(2, len(b)) + b
        elif k is TermKind.BYTES:
            out += _head(2, len(v)) + v  # type: ignore[arg-type,operator]
        elif k is TermKind.STRING:
            b = v.encode()  # type: ignore[union-attr]
            out += _head(3, len(b)) + b
        elif k in (TermKind.LIST, TermKind.LIST_I, TermKind.MAP, TermKind.MAP_I):
            items = list(v)  # type: ignore[call-overload]
            indef = k in (TermKind.LIST_I, TermKind.MAP_I)
            is_map = k in (TermKind.MAP, TermKind.MAP_I)
            out += (
                b"\x9f"
                if k is TermKind.LIST_I
                else b"\xbf"
                if indef
                else _head(5 if is_map else 4, len(items))
            )
            flat = [x for pair in items for x in pair] if is_map else items
            if indef:
                stack.append(b"\xff")
            stack.extend(reversed(flat))
        elif k is TermKind.TAGGED:
            tag, inner = v  # type: ignore[misc]
            out += _head(6, tag)
            stack.append(inner)
        elif k is TermKind.BOOL:
            out += b"\xf5" if v else b"\xf4"
        elif k is TermKind.NULL:
            out += b"\xf6"
        elif k is TermKind.SIMPLE:
            out += bytes([0xE0 + v]) if v < 24 else b"\xf8" + bytes([v])  # type: ignore[operator]
        elif k is TermKind.HALF:
            out += b"\xf9" + struct.pack(">e", v)
        elif k is TermKind.FLOAT:
            out += b"\xfa" + struct.pack(">f", v)
        elif k is TermKind.DOUBLE:
            out += b"\xfb" + struct.pack(">d", v)
        else:  # TBytesI / TStringI: chunk boundaries are not kept
            raise ValueError(k)


def test_golden_corpus_is_not_empty() -> None:
    assert len(GOLDENS) >= 450
    assert any(name.endswith("Block_Conway") for name, _ in GOLDENS)
    assert any("byron/ledger" in name for name, _ in GOLDENS)


def test_haskell_goldens_decode_and_reencode() -> None:
    problems = []
    for name, data in GOLDENS:
        try:
            term = _term(data)
        except DecoderError as e:
            problems.append(f"{name}: {e}")
            continue
        if name in NOT_CBORG_ENCODED:
            continue
        out = bytearray()
        _encode_term(term, out)
        if bytes(out) != data:
            problems.append(f"{name}: re-encoding differs")
    assert not problems, "\n".join(problems)


def test_mainnet_block_with_noncanonical_bignum_decodes() -> None:
    (name,) = NOT_CBORG_ENCODED
    data = dict(GOLDENS)[name]
    _term(data)
    assert bytes.fromhex("c24100") in data


def _gentx_body(d: Decoder) -> tuple[int, bytes]:
    # GenTx: NS [era index, tag 24 (tx)] (O.C.HardFork.Combinator.AcrossEras encodeNS;
    # Shelley GenTx = wrapCBORinCBOR tx, O/C/Shelley/Ledger/Mempool.hs); tx = [body, ...].
    d.decode_list_len_of(2)
    era = d.decode_word8()

    def tx(d: Decoder) -> bytes:
        n = d.decode_list_len()
        _, body = d.with_slice(lambda d: d.skip_term())
        for _ in range(n - 1):
            d.skip_term()
        return body

    return era, decode_nested_cbor(d, tx)


def _gentx_id(d: Decoder) -> tuple[int, bytes]:
    d.decode_list_len_of(2)
    return d.decode_word8(), d.decode_fixed_sized(32)


@pytest.mark.parametrize(
    ("era", "index"),
    [("Shelley", 1), ("Allegra", 2), ("Mary", 3), ("Alonzo", 4), ("Babbage", 5), ("Conway", 6)],
)
def test_with_slice_gives_the_haskell_txid(era: str, index: int) -> None:
    gentx = (CONSENSUS_GOLDEN / f"CardanoNodeToNodeVersion2/GenTx_{era}").read_bytes()
    gentx_id = (CONSENSUS_GOLDEN / f"CardanoNodeToNodeVersion2/GenTxId_{era}").read_bytes()
    got_era, body = decode_full_decoder(Version(9), "GenTx", _gentx_body, gentx)
    id_era, txid = decode_full_decoder(Version(9), "GenTxId", _gentx_id, gentx_id)
    assert got_era == id_era == index
    assert hashlib.blake2b(body, digest_size=32).digest() == txid
