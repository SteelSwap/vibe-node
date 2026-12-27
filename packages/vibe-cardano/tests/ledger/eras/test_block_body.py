"""Shelley and Alonzo block bodies: segments, body hash and size (m7.1.12a).

Haskell: ``Cardano.Ledger.Shelley.BlockBody.Internal`` and
``Cardano.Ledger.Alonzo.BlockBody.Internal`` (cardano-ledger 8af7a3a9), with
the per-era ``Block`` codecs (``decodeRecordNamed "Block"``).

Evidence, strongest first:

* **Haskell-adopted chain**: every Shelley-based block of the preview
  ImmutableDB chunks an 11.2.4 node wrote
  (``tests/fixtures/haskell-db/preview/immutable``). Haskell's ChainSel ran
  ``blockMatchesHeader`` (``hashBlockBody body == pHeaderBodyHash``) and the
  BBODY size check (``bBodySize == hBbsize``) on each, so the body hash and
  size computed from the segments' original bytes must equal the header's.
* **Haskell goldens**: ``disk/Block_{Shelley..Conway}`` (ouroboros-consensus
  ``Test.Consensus.Shelley.Examples``), the Alonzo ``block.cbor``
  (``cborAnnGoldenSpec`` of ``pleBlock ledgerExamplesAlonzo``) and the
  mainnet Alonzo block of ``hex-block-node-issue-4228.cbor``. The examples'
  headers carry ``bhash`` = the body's ``hashBlockBody`` and the literal
  ``bsize = 2345`` (cardano-protocol-tpraos testlib
  ``Test/Cardano/Protocol/TPraos/Examples.hs:138``, copied into the Praos
  header by ``Test/Consensus/Shelley/Examples.hs:271``), so for them the
  hash is checked against the header and the size only on the real blocks.
* **Oracle verdicts** (frozen, pinned image): 202 structural mutations of
  those blocks, each given Haskell's accept/reject, failure offset and text,
  or the exception Haskell throws when it builds the transactions
  (``tests/ledger/eras/golden/block_body.oracle.jsonl``,
  ``python -m vibe.tools.oracle.block_body_vectors``).
"""

from __future__ import annotations

import binascii
import hashlib
import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
    Version,
)
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.alonzo.block_body import (
    AlignedValidFlagsError,
    AlonzoBlockBody,
    AlonzoSegWitTx,
    aligned_valid_flags,
    hash_alonzo_seg_wits,
    mk_alonzo_block_body,
    non_validating_indices,
)
from vibe.cardano.ledger.eras.shelley.block_body import (
    SegWitTx,
    ShelleyBlockBody,
    hash_shelley_seg_wits,
    mk_shelley_block_body,
)
from vibe.cardano.serialization import cardano_block as cb

pytestmark = pytest.mark.golden

TESTS = Path(__file__).resolve().parents[2]
REPO = Path(__file__).resolve().parents[5]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
N2N = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
ALONZO_GOLDEN = REPO / "vendor/cardano-ledger/eras/alonzo/test-suite/golden"
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
VECTORS = Path(__file__).resolve().parent / "golden/block_body.oracle.jsonl"
META = VECTORS.with_name("block_body.oracle.meta.json")

#: ``bsize = 2345`` of the example header (TPraos/Examples.hs:138).
EXAMPLE_BSIZE = 2345

needs_goldens = pytest.mark.skipif(
    not DISK.is_dir() or not ALONZO_GOLDEN.is_dir(),
    reason="vendor/ouroboros-consensus or vendor/cardano-ledger is not checked out",
)


def _decode(era: str, raw: bytes) -> lb.Block:
    return decode_full(lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), raw)


def _reencode(era: str, blk: lb.Block) -> bytes:
    return serialize_encoding(lb.era_version(era), lambda e: lb.encode_block(e, blk))


def _rebuilt(era: str, body: ShelleyBlockBody | AlonzoBlockBody):
    v = lb.era_version(era)
    if isinstance(body, ShelleyBlockBody):
        return mk_shelley_block_body(body.sbb_txs, v)
    return mk_alonzo_block_body(body.txs(), v)


def _golden_blocks() -> list[tuple[str, str, bytes]]:
    out = []
    for era in lb.SHELLEY_BASED_ERAS:
        disk = decode_full(
            Version(0), "CardanoBlock", cb.decode_disk_block, (DISK / f"Block_{era}").read_bytes()
        )
        out.append((f"disk/Block_{era}", era, disk.raw))
    out.append(("alonzo/block.cbor", "Alonzo", (ALONZO_GOLDEN / "block.cbor").read_bytes()))
    return out


def _block_4228() -> bytes:
    return binascii.unhexlify(
        (ALONZO_GOLDEN / "hex-block-node-issue-4228.cbor").read_bytes().strip()
    )


def _immutable_blocks() -> list[tuple[str, str, bytes]]:
    """Every Shelley-based block of the fixture chunks: (id, era, ledger block bytes)."""
    out = []
    for chunk in sorted(IMMUTABLE.glob("*.chunk")):
        data = chunk.read_bytes()
        sec = chunk.with_suffix(".secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        for i, (a, b) in enumerate(zip(offs, offs[1:], strict=False)):
            blk = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, data[a:b])
            if blk.era_index != 0:
                out.append((f"{chunk.stem}/{i}", ERA_NAMES[blk.era_index], blk.raw))
    return out


# ---------------------------------------------------------------------------
# Haskell goldens
# ---------------------------------------------------------------------------


@needs_goldens
@pytest.mark.parametrize("case", _golden_blocks() if DISK.is_dir() else [], ids=lambda c: c[0])
def test_golden_body_hash_is_the_headers(case: tuple[str, str, bytes]) -> None:
    """The segments' hash is the example header's ``bhash``; the block re-encodes to its bytes."""
    _, era, raw = case
    blk = _decode(era, raw)
    assert lb.hash_block_body(blk.block_body) == blk.block_header.body.body_hash
    # The example header's size is a literal, not the body's (module docstring).
    assert blk.block_header.body.body_size == EXAMPLE_BSIZE
    assert (
        lb.block_body_size(blk.block_body)
        == len(raw) - len(blk.block_header.memo.original_bytes) - 1
    )
    assert _reencode(era, blk) == raw


@needs_goldens
def test_node_issue_4228_block_hash_and_size_are_the_headers() -> None:
    """A mainnet Alonzo block with 18 transactions (Alonzo Golden.hs:233-246)."""
    raw = _block_4228()
    blk = _decode("Alonzo", raw)
    body = blk.block_body
    assert isinstance(body, AlonzoBlockBody)
    assert len(body.txs()) == 18
    assert body.hash == blk.block_header.body.body_hash
    assert body.size == blk.block_header.body.body_size
    assert _reencode("Alonzo", blk) == raw


@needs_goldens
@pytest.mark.parametrize("case", _golden_blocks() if DISK.is_dir() else [], ids=lambda c: c[0])
def test_constructor_reproduces_the_golden_body(case: tuple[str, str, bytes]) -> None:
    """The pattern constructor over the golden's tx byte slices gives its exact segments and hash."""
    _, era, raw = case
    body = _decode(era, raw).block_body
    assert _rebuilt(era, body) == body


@needs_goldens
def test_constructor_reproduces_the_4228_body() -> None:
    body = _decode("Alonzo", _block_4228()).block_body
    assert _rebuilt("Alonzo", body) == body


# ---------------------------------------------------------------------------
# The Haskell-adopted chain
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def chain() -> list[tuple[str, str, bytes]]:
    return _immutable_blocks()


def test_adopted_chain_body_hash_and_size_are_the_headers(
    chain: list[tuple[str, str, bytes]],
) -> None:
    """Haskell checked hash and size on every block it adopted; they agree here."""
    by_era: dict[str, int] = {}
    bad = []
    for i, era, raw in chain:
        blk = _decode(era, raw)
        hb = blk.block_header.body
        by_era[era] = by_era.get(era, 0) + 1
        if (
            lb.hash_block_body(blk.block_body) != hb.body_hash
            or lb.block_body_size(blk.block_body) != hb.body_size
        ):
            bad.append(i)
        assert _reencode(era, blk) == raw
    assert not bad
    assert by_era == {"Alonzo": 432, "Conway": 460}


def test_constructor_reproduces_every_adopted_body(chain: list[tuple[str, str, bytes]]) -> None:
    """The constructor gives each adopted body's exact bytes, unless its producer wrote indefinite segments.

    26 of the 460 Conway blocks have all four segments indefinite-length
    (``9f ... ff`` / ``bf ... ff``): another producer's encoder. Haskell
    adopted them (its decoder takes both forms, ``bodies_indefinite`` in the
    oracle vectors), but its own constructor writes definite heads up to 23
    items, so for those only the transactions are compared; their hash and
    size still match the header (the test above), being over the original bytes.
    """
    reproduced = indefinite = txs = 0
    for _i, era, raw in chain:
        body = _decode(era, raw).block_body
        rebuilt = _rebuilt(era, body)
        assert isinstance(body, AlonzoBlockBody) and isinstance(rebuilt, AlonzoBlockBody)
        txs += len(body.abb_tx_bodies)
        if rebuilt == body:
            reproduced += 1
            continue
        assert [s[:1] for s in body.segments()] == [b"\x9f", b"\x9f", b"\xbf", b"\x9f"]
        assert rebuilt.txs() == body.txs()
        indefinite += 1
    assert (reproduced, indefinite) == (866, 26)
    assert txs > 0


# ---------------------------------------------------------------------------
# Oracle verdicts on mutated bodies
# ---------------------------------------------------------------------------

ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines()]
FAILURE = re.compile(
    r'DecoderErrorDeserialiseFailure "Block" \(DeserialiseFailure (\d+) (".*")\)', re.DOTALL
)
LEFTOVER = re.compile(r'DecoderErrorLeftover "Block" (".*")', re.DOTALL)
SIZE = re.compile(r"Size mismatch when decoding (.*)\.\nExpected (\d+), but found (\d+)\.")


def test_vectors_are_from_a_pinned_image() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    meta = json.loads(META.read_text())
    assert is_pinned(meta["image_id"])
    assert meta["rows"] == len(ROWS)


@pytest.fixture(scope="module")
def corpus() -> dict[str, dict]:
    from vibe.tools.oracle.block_body_vectors import cases

    if not DISK.is_dir() or not ALONZO_GOLDEN.is_dir():
        pytest.skip("vendor/ouroboros-consensus or vendor/cardano-ledger is not checked out")
    return {r["id"]: r for r in cases()}


def test_vectors_cover_the_corpus(corpus: dict[str, dict]) -> None:
    assert [r["id"] for r in ROWS] == list(corpus)
    for r in ROWS:
        assert (
            hashlib.sha256(bytes.fromhex(corpus[r["id"]]["cbor"])).hexdigest() == r["cbor_sha256"]
        )


def _cause(e: BaseException, cls: type) -> BaseException | None:
    c: BaseException | None = e
    while c is not None and not isinstance(c, cls):
        c = c.__cause__
    return c


@pytest.mark.oracle
@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_vibe_verdict_is_haskells(row: dict, corpus: dict[str, dict]) -> None:
    """Same accept/reject, failure offset and text; Haskell's exception rows decode and then fail to align."""
    era = row["era"]
    data = bytes.fromhex(corpus[row["id"]]["cbor"])
    if row["ok"] is None:
        assert "replicate takes a nonnegative integer argument" in row["exception"]
        body = _decode(era, data).block_body
        with pytest.raises(AlignedValidFlagsError):
            body.txs()  # type: ignore[union-attr]
        return
    if row["ok"]:
        blk = _decode(era, data)
        if isinstance(blk.block_body, AlonzoBlockBody):
            blk.block_body.txs()  # Haskell builds the transactions too
        return
    with pytest.raises((DecoderErrorDeserialiseFailure, DecoderErrorLeftover)) as info:
        _decode(era, data)
    got = info.value
    if m := LEFTOVER.fullmatch(row["error"]):
        # Every leftover row is one trailing 0x00 byte (Haskell shows it "\\NUL").
        assert m.group(1) == '"\\NUL"', row["error"]
        assert isinstance(got, DecoderErrorLeftover)
        assert got.leftover == b"\x00"
        return
    m = FAILURE.fullmatch(row["error"])
    assert m, row["error"]
    assert isinstance(got, DecoderErrorDeserialiseFailure)
    assert got.offset == int(m.group(1)), f"vibe {got}, Haskell {row['error']}"
    message = json.loads(m.group(2))
    if size := SIZE.fullmatch(message):
        cause = _cause(got, DecoderErrorSizeMismatch)
        assert isinstance(cause, DecoderErrorSizeMismatch)
        assert (cause.label, cause.expected, cause.actual) == (
            size.group(1),
            int(size.group(2)),
            int(size.group(3)),
        )
    else:
        assert got.message == message, f"vibe {got.message!r}, Haskell {message!r}"


# ---------------------------------------------------------------------------
# Strict codec registration (m7.1.7)
# ---------------------------------------------------------------------------


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(lb, "_TX_PARTS", dict(lb._DEFAULT_TX_PARTS))
    lb.register_block_decoders()
    lb.register_block_decoders()  # idempotent


#: Eras whose owner has not landed its tx part decoders (Conway's landed in m7.1.12b).
UNLANDED_ERAS = tuple(e for e in lb.SHELLEY_BASED_ERAS if e not in lb._TX_PARTS_MODULE)


@needs_goldens
@pytest.mark.parametrize("era", UNLANDED_ERAS)
def test_strict_codec_names_the_tx_decoder_owner(era: str, registry: None) -> None:
    """The registered decoder reaches the first transaction part, then names its owner."""
    with pytest.raises(NotImplementedError, match="m7.1.15"):
        decode_full(
            Version(0),
            "CardanoBlock",
            cb.decode_disk_block_strict,
            (DISK / f"Block_{era}").read_bytes(),
        )


@needs_goldens
@pytest.mark.parametrize("era", lb.SHELLEY_BASED_ERAS)
def test_strict_codec_decodes_an_empty_body_in_place(era: str, registry: None) -> None:
    """With no transaction to judge, the strict codec decodes the whole block (disk and N2N)."""
    disk = decode_full(
        Version(0), "CardanoBlock", cb.decode_disk_block, (DISK / f"Block_{era}").read_bytes()
    )
    golden = _decode(era, disk.raw)
    v = lb.era_version(era)
    empty = (
        mk_shelley_block_body([], v)
        if era in ("Shelley", "Allegra", "Mary")
        else mk_alonzo_block_body([], v)
    )
    raw = serialize_encoding(v, lambda e: lb.encode_block(e, lb.Block(golden.block_header, empty)))
    data = cb.encode_disk_block(cb.CardanoBlock(disk.era_index, raw))
    blk, value = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, data)
    assert blk.raw == raw
    assert value.block_body == empty
    assert value.block_header.memo.original_bytes == golden.block_header.memo.original_bytes
    _, value = decode_full(
        Version(0), "CardanoBlock", cb.decode_n2n_block_strict, cb.encode_n2n_block(blk)
    )
    assert value.block_body == empty


@needs_goldens
@pytest.mark.parametrize("era", lb.SHELLEY_BASED_ERAS)
def test_strict_codec_runs_registered_tx_parts(
    era: str, registry: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the owner registers part decoders, the golden decodes with them, at eraProtVerLow."""
    monkeypatch.setattr(lb, "_TX_PARTS", dict(lb._DEFAULT_TX_PARTS))  # undo the landed eras'
    seen: list[int] = []

    def part(d):  # type: ignore[no-untyped-def]
        seen.append(int(d.version))
        d.skip_term()

    lb.register_tx_part_decoders(era, lb.TxPartDecoders(part, part, part))
    with pytest.raises(ValueError, match="already registered"):
        lb.register_tx_part_decoders(era, lb.TxPartDecoders(part, part, part))
    data = (N2N / f"Block_{era}").read_bytes()
    blk, value = decode_full(Version(0), "CardanoBlock", cb.decode_n2n_block_strict, data)
    assert value.block_body == _decode(era, blk.raw).block_body
    assert seen and set(seen) == {int(lb.era_version(era))}


# ---------------------------------------------------------------------------
# Units of the port
# ---------------------------------------------------------------------------


def test_aligned_valid_flags_inverts_non_validating_indices() -> None:
    txs = [AlonzoSegWitTx(b"\x80", b"\xa0", v) for v in (True, False, True, False, False)]
    idxs = non_validating_indices(txs)
    assert idxs == [1, 3, 4]
    assert aligned_valid_flags(5, idxs) == [t.is_valid for t in txs]
    assert aligned_valid_flags(0, []) == []
    for bad in ([1, 0], [0, 0]):
        with pytest.raises(AlignedValidFlagsError):
            aligned_valid_flags(2, bad)


def test_segment_hashes_are_the_hash_of_the_part_hashes() -> None:
    """``hashPart`` each segment with Blake2b-256, then ``hashLazy`` the concatenation (I:220-238)."""

    def h(b: bytes) -> bytes:
        return hashlib.blake2b(b, digest_size=32).digest()

    a, b, c, d = b"\x80", b"\x80", b"\xa0", b"\x80"
    assert hash_shelley_seg_wits(a, b, c) == h(h(a) + h(b) + h(c))
    assert hash_alonzo_seg_wits(a, b, c, d) == h(h(a) + h(b) + h(c) + h(d))


def test_constructor_uses_the_variable_length_rule() -> None:
    """Definite up to 23 transactions, indefinite from 24 (``encodeFoldableEncoder``, ``encodeList``)."""
    v = lb.era_version("Conway")
    for n, head in ((23, b"\x97"), (24, b"\x9f")):
        txs = [AlonzoSegWitTx(b"\xa0", b"\xa0", False, b"\xa0") for _ in range(n)]
        body = mk_alonzo_block_body(txs, v)
        assert body.abb_txs_body_bytes[:1] == head
        assert body.abb_txs_is_valid_bytes[:1] == head
        assert body.abb_txs_aux_data_bytes[:1] == (b"\xb7" if n == 23 else b"\xbf")


def test_tx_bytes_split_into_their_parts() -> None:
    body, wits, aux = b"\xa1\x00\x80", b"\xa0", b"\xa1\x00\x01"
    assert SegWitTx.from_tx_bytes(b"\x83" + body + wits + aux) == SegWitTx(body, wits, aux)
    assert SegWitTx.from_tx_bytes(b"\x83" + body + wits + b"\xf6") == SegWitTx(body, wits, None)
    assert AlonzoSegWitTx.from_tx_bytes(
        b"\x84" + body + wits + b"\xf4" + b"\xf6"
    ) == AlonzoSegWitTx(body, wits, False, None)
    with pytest.raises(Exception):
        AlonzoSegWitTx.from_tx_bytes(b"\x83" + body + wits + b"\xf6")
