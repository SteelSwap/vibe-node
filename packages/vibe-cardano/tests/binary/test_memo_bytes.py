"""MemoBytes keeps the bytes a value arrived in, and every hash is taken over them.

Haskell: ``Cardano.Ledger.MemoBytes.Internal`` (``MemoBytes``, ``decodeMemoized``,
``mkMemoized``, ``memoBytes``) and ``Cardano.Ledger.Hashes`` (``SafeToHash``,
``hashAnnotated``), vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/.

The hashes are Haskell's, never vibe's own: the ``TxId`` the 11.2.4 ledger
oracle computes over non-canonically written Conway transactions and bodies
(``decode`` rows of ``golden/coders.oracle.jsonl``, ``hash_from_original_bytes``),
and the ``GenTxId`` goldens of ouroboros-consensus-cardano for every
Shelley-based era.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from vibe.cardano.binary.coders import Rec, To
from vibe.cardano.binary.decoder import decode_list
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
    decode_full_decoder,
    decode_nested_cbor,
)
from vibe.cardano.binary.encoder import serialize, serialize_encoding
from vibe.cardano.binary.memo_bytes import (
    MemoBytes,
    SafeHash,
    contents_eq,
    decode_memo_bytes,
    decode_memoized,
    extract_hash,
    get_memo_raw_bytes,
    get_memo_raw_type,
    get_memo_safe_hash,
    hash_annotated,
    memo_bytes,
    mk_memo_bytes,
    mk_memoized,
    original_bytes,
    original_bytes_size,
    unsafe_make_safe_hash,
)
from vibe.cardano.binary.term import decode_term

from .coders_corpus import MEMO_CASES

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parent / "golden" / "coders.oracle.jsonl"
MEMO_ROWS = {
    r["id"]: r
    for r in (json.loads(line) for line in GOLDEN.read_text().splitlines() if line)
    if r["op"] == "decode"
}
CONSENSUS_GOLDEN = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
V9 = Version(9)


def _blake(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=32).digest()


def _tx_body_memo(d: Decoder) -> MemoBytes:
    """A transaction ``[body, wits, valid, aux]`` with its body memoized."""
    n = d.decode_list_len()
    body = decode_memoized(d, decode_term)
    for _ in range(n - 1):
        decode_term(d)
    return body


def test_golden_covers_the_memo_cases() -> None:
    assert [m.id for m in MEMO_CASES] == list(MEMO_ROWS)


@pytest.mark.parametrize("case", MEMO_CASES, ids=[m.id for m in MEMO_CASES])
def test_hash_is_haskells_txid_over_the_original_bytes(case) -> None:
    row = MEMO_ROWS[case.id]
    assert row["ok"], row["error"]
    want = bytes.fromhex(row["hash"])
    if case.kind == "txbody":
        memo = decode_memo_bytes(V9, case.data, decode_term)
    else:
        memo = decode_full_decoder(V9, case.id, _tx_body_memo, case.data)
    assert memo.original_bytes == bytes.fromhex(case.body)
    assert memo.safe_hash() == want
    # Haskell's TxId is the hash of the body exactly as written ...
    assert want == _blake(bytes.fromhex(case.body))


def test_non_canonical_bodies_have_their_own_txids() -> None:
    """Re-encoding would collapse these to one TxId; Haskell keeps them apart."""
    hashes = {MEMO_ROWS[m.id]["hash"] for m in MEMO_CASES if m.kind == "txbody"}
    assert len(hashes) == len([m for m in MEMO_CASES if m.kind == "txbody"])


@pytest.mark.parametrize(
    ("era", "index"),
    [("Shelley", 1), ("Allegra", 2), ("Mary", 3), ("Alonzo", 4), ("Babbage", 5), ("Conway", 6)],
)
def test_memoized_body_hashes_to_the_gentxid_golden(era: str, index: int) -> None:
    def gentx(d: Decoder) -> MemoBytes:
        d.decode_list_len_of(2)
        assert d.decode_word8() == index
        return decode_nested_cbor(d, _tx_body_memo)

    def gentx_id(d: Decoder) -> bytes:
        d.decode_list_len_of(2)
        assert d.decode_word8() == index
        return d.decode_fixed_sized(32)

    memo = decode_full_decoder(
        V9, "GenTx", gentx, (CONSENSUS_GOLDEN / f"GenTx_{era}").read_bytes()
    )
    txid = decode_full_decoder(
        V9, "GenTxId", gentx_id, (CONSENSUS_GOLDEN / f"GenTxId_{era}").read_bytes()
    )
    assert memo.safe_hash() == txid
    assert hash_annotated(memo) == txid


def test_memoized_bytes_are_a_copy_not_a_view() -> None:
    """``mkMemoBytesForce`` copies: a memo never pins the buffer it came from."""
    buf = bytearray(bytes.fromhex("9f1817ff"))
    memo = decode_full_decoder(V9, "m", lambda d: decode_memoized(d, decode_term), bytes(buf))
    assert type(memo.original_bytes) is bytes
    view = memoryview(buf)
    m2 = mk_memo_bytes(1, view)
    buf[0] = 0
    assert type(m2.original_bytes) is bytes and m2.original_bytes == bytes.fromhex("9f1817ff")


def test_re_encoding_a_memo_writes_its_original_bytes() -> None:
    """``EncCBOR (MemoBytes t)`` = ``encodePreEncoded`` (Internal.hs:167-168)."""
    raw = bytes.fromhex("9f1817ff")  # [23] with a widened head, indefinite
    memo = decode_memo_bytes(V9, raw, lambda d: decode_list(d, lambda d: d.decode_int()))
    assert memo.raw_type == [23]
    assert serialize(V9, memo) == raw
    assert (
        serialize_encoding(V9, lambda e: (e.encode_list_len(1), memo.enc_cbor(e))) == b"\x81" + raw
    )


def test_mk_memoized_serialises_once() -> None:
    """``mkMemoized v raw`` memoizes ``serialize v raw`` (Internal.hs:296-297)."""
    memo = mk_memoized(V9, 2**64)
    assert memo.original_bytes == bytes.fromhex("c249010000000000000000")
    assert memo.safe_hash() == _blake(memo.original_bytes)
    assert original_bytes_size(memo) == memo.original_bytes_size() == 11


def test_memo_bytes_of_a_coder() -> None:
    """``memoBytes v t = mkMemoBytes (runE t) (serialize v (encode t))`` (Internal.hs:244-245)."""
    memo = memo_bytes(V9, Rec(lambda a, b: (a, b)) >> To(1) >> To(True))
    assert memo.raw_type == (1, True)
    assert memo.original_bytes == bytes.fromhex("8201f5")


def test_equality_compares_bytes_and_value() -> None:
    """``Eq`` compares bytes and value; ``Ord`` bytes first; ``contentsEq`` values only."""
    a = mk_memo_bytes([23], bytes.fromhex("8117"))
    b = mk_memo_bytes([23], bytes.fromhex("811817"))
    assert a != b and contents_eq(a, b)
    assert a == mk_memo_bytes([23], bytes.fromhex("8117"))
    assert sorted([b, a]) == [a, b]  # 81 17 < 81 18 17


def test_memoized_accessors_and_safe_to_hash() -> None:
    class Wrapper:
        def __init__(self, memo: MemoBytes) -> None:
            self.memo = memo

    m = mk_memo_bytes("x", bytes.fromhex("6178"))
    w = Wrapper(m)
    assert get_memo_raw_type(w) == "x"
    assert get_memo_raw_bytes(w) == m.original_bytes == original_bytes(w)
    assert get_memo_safe_hash(w) == m.safe_hash() == hash_annotated(w) == hash_annotated(m)
    assert original_bytes(b"\x01") == b"\x01"
    h = unsafe_make_safe_hash(bytes(32))
    assert extract_hash(h) == bytes(32) and isinstance(h, bytes)
    assert SafeHash(bytes(32)) == h
    with pytest.raises(ValueError):
        unsafe_make_safe_hash(b"short")


def test_decode_memo_bytes_errors_like_decode_full_annotator() -> None:
    with pytest.raises(DecoderErrorLeftover):
        decode_memo_bytes(V9, bytes.fromhex("0000"), decode_term)
    with pytest.raises(DecoderErrorDeserialiseFailure):
        decode_memo_bytes(V9, bytes.fromhex("81"), decode_term)
