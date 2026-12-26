"""Real preview headers, as Haskell nodes wrote and accepted them, decode and verify.

Three Haskell-written sources, all in the repository:

* ``../fixtures/preview_headers.json``: 100 Conway headers from a Haskell
  node's preview ImmutableDB (10 blocks from each of 10 chunks), each with its
  hash from the ImmutableDB secondary index;
* ``tests/fixtures/haskell-db/preview/immutable/3038{0,1,2}``: three complete
  Conway chunks written by cardano-node 11.2.4, with their secondary indexes
  (block offset, header offset and size, header hash);
* ``tests/fixtures/praos/preview/headers_*.cbor``: every header of three slot
  ranges (Babbage epoch 200, Conway epochs 1038 and 1039) cut out of an
  ImmutableDB, a chain segment each.

For every header vibe must give the Haskell header hash
(``headerHash``, from the original bytes) and size, decode at the era's
``eraProtVerLow``, and its :func:`signable_representation` must be the
message the pool's KES key signed: ``verifySignedKES`` with the OCert hot key
at ``kesPeriod slot - c_0`` verifies over it (``doValidateKESSignature``,
ouroboros-consensus Praos.hs:626-645), as do the OCert cold signature over
``ocertToSignable`` and ``proofToHash`` of the VRF proof. Haskell accepted
every one of these headers, so each check is a verdict it has already given.

The whole preview history (rework plan §4.4, module m7.1.12's gate) needs a
preview ImmutableDB and runs on the devnet host: see
:func:`test_full_preview_history`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.crypto.vrf import vrf_proof_to_hash
from vibe.cardano.protocol.praos.header import (
    Header,
    decode_header,
    header_hash,
    header_size,
    kes_period,
    mk_header,
    signable_representation,
)

from . import header_corpus as hc

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

TESTS = Path(__file__).resolve().parents[2]
PREVIEW = json.loads((TESTS / "protocol/fixtures/preview_headers.json").read_text())
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
PRAOS = TESTS / "fixtures/praos/preview"
GENESIS = json.loads(
    (hc.REPO / "infra/preview-deploy/haskell-preview/config/shelley-genesis.json").read_text()
)
SLOTS_PER_KES_PERIOD = GENESIS["slotsPerKESPeriod"]
CONWAY = ERA_PROT_VER_LOW["Conway"]
BABBAGE = ERA_PROT_VER_LOW["Babbage"]


def _check_crypto(h: Header) -> None:
    body = h.body
    oc = body.ocert
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - oc.kes_period
    msg = signable_representation(body)
    assert kes_verify(oc.vk_hot, CARDANO_KES_DEPTH, t, h.sig, msg)
    assert not kes_verify(oc.vk_hot, CARDANO_KES_DEPTH, t + 1, h.sig, msg)
    assert verify_ocert_cold_sig(body.issuer_vk, oc)
    assert vrf_proof_to_hash(body.vrf_res.proof) == body.vrf_res.output


def _check_bytes(h: Header, raw: bytes) -> None:
    # Haskell wrote these canonically: the KES message is the body slice, and
    # vibe's encoder rebuilds the header byte for byte.
    body_raw, _ = hc.items(raw)
    assert signable_representation(h.body) == body_raw
    assert mk_header(h.body, h.sig) == h


def test_preview_fixture_size() -> None:
    assert len(PREVIEW["headers"]) == 100
    assert PREVIEW["slots_per_kes_period"] == SLOTS_PER_KES_PERIOD


@pytest.mark.parametrize(
    "row", PREVIEW["headers"], ids=[str(r["slot"]) for r in PREVIEW["headers"]]
)
def test_preview_header(row: dict[str, object]) -> None:
    raw = bytes.fromhex(str(row["header"]))
    h = decode_full(CONWAY, "Header", decode_header, raw)
    assert header_hash(h).hex() == row["hash"]
    assert header_size(h) == len(raw)
    assert h.body.slot_no == row["slot"]
    _check_bytes(h, raw)
    _check_crypto(h)


def _chunk_headers(chunk: int) -> list[tuple[bytes, bytes, int]]:
    """``(header bytes, index hash, index header size)`` per secondary entry."""
    data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
    sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
    assert len(sec) % 56 == 0
    out = []
    for i in range(0, len(sec), 56):
        e = sec[i : i + 56]  # Secondary.Entry (Secondary.hs:60-104)
        block_offset = int.from_bytes(e[0:8])
        header_offset = int.from_bytes(e[8:10])
        size = int.from_bytes(e[10:12])
        start = block_offset + header_offset
        assert data[block_offset : block_offset + 2] == b"\x82\x07"  # Conway disk tag
        out.append((data[start : start + size], e[16:48], size))
    return out


@pytest.mark.parametrize("chunk", [30380, 30381, 30382])
def test_immutable_db_chunk(chunk: int) -> None:
    """Every header of a Haskell-written chunk hashes to its secondary-index hash."""
    entries = _chunk_headers(chunk)
    assert entries
    for raw, index_hash, size in entries:
        h = decode_full(CONWAY, "Header", decode_header, raw)
        assert header_hash(h) == index_hash
        assert header_size(h) == size
        _check_bytes(h, raw)
        _check_crypto(h)


def _segment(name: str) -> list[bytes]:
    data = (PRAOS / name).read_bytes()
    out, i = [], 0
    while i < len(data):
        j = hc.skip(data, i)
        out.append(data[i:j])
        i = j
    return out


# The era comes from the hard-fork history (the README: Babbage epoch 200,
# Conway epochs 1038-1039), never from the header: ``hbProtVer`` is the
# forging node's version, so Babbage-era blocks here already carry 9.
SEGMENTS = {
    "headers_17331829_17340524.cbor": BABBAGE,
    "headers_89735035_89743744.cbor": CONWAY,
    "headers_89765263_89771093.cbor": CONWAY,
}


@pytest.mark.parametrize("name", list(SEGMENTS))
def test_chain_segment(name: str) -> None:
    """A run of consecutive headers: each one's ``hbPrev`` is the previous one's hash."""
    raws = _segment(name)
    assert len(raws) > 50
    prev: bytes | None = None
    for raw in raws:
        h = decode_full(SEGMENTS[name], "Header", decode_header, raw)
        assert header_hash(h) == hashlib.blake2b(raw, digest_size=32).digest()
        if prev is not None:
            assert h.body.prev_hash == prev
        prev = header_hash(h)
        _check_bytes(h, raw)
        _check_crypto(h)


def test_tampered_header_fails() -> None:
    """One flipped bit in the body or in the OCert signature fails its check."""
    raw = bytes.fromhex(str(PREVIEW["headers"][0]["header"]))
    h = decode_full(CONWAY, "Header", decode_header, raw)
    body = h.body
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - body.ocert.kes_period
    msg = bytearray(signable_representation(body))
    msg[-1] ^= 1
    assert not kes_verify(body.ocert.vk_hot, CARDANO_KES_DEPTH, t, h.sig, bytes(msg))
    from dataclasses import replace

    bad = replace(body.ocert, sigma=bytes([body.ocert.sigma[0] ^ 1]) + body.ocert.sigma[1:])
    assert not verify_ocert_cold_sig(body.issuer_vk, bad)


def test_kes_period_is_slot_division() -> None:
    """``kesPeriod`` (OCert.hs:129-134): integer division; zero slots per period is an error."""
    assert kes_period(SLOTS_PER_KES_PERIOD - 1, SLOTS_PER_KES_PERIOD) == 0
    assert kes_period(SLOTS_PER_KES_PERIOD, SLOTS_PER_KES_PERIOD) == 1
    with pytest.raises(ValueError, match="set to zero"):
        kes_period(1, 0)


@pytest.mark.devnet
@pytest.mark.skip(
    reason="needs a full preview ImmutableDB on the devnet host; the gate check of m7.1.12, "
    "held by part 1.12b (VNODE-719) until a preview ImmutableDB is on the devnet host; "
    "the gate stays on VNODE-534 "
    "(rework plan §4.4: every header hash = the Haskell secondary-index hash)"
)
def test_full_preview_history() -> None:
    """Every preview header since the Babbage hard fork, against its secondary index.

    Runs where a preview ImmutableDB is (the devnet host), with
    ``VIBE_PREVIEW_IMMUTABLE`` naming its ``immutable`` directory: for every
    chunk, the checks of :func:`test_immutable_db_chunk`.
    """
    raise AssertionError("not reached")
