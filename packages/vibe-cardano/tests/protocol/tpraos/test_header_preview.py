"""Real TPraos headers, as Haskell nodes wrote and accepted them, decode and verify.

The preview ImmutableDB chunks ``00000`` and ``00001`` in
``tests/fixtures/haskell-db/preview/immutable`` (Alonzo era, disk tag 5,
copied from a preview Mithril snapshot, SHA-256 in its README) hold the first
432 blocks of preview, each with its header hash and size in the secondary
index. For every header vibe must

* give the Haskell ``bhHash`` (from the original bytes) and size, decoding at
  Alonzo's ``eraProtVerLow`` (5);
* rebuild the header byte for byte (:func:`mk_bheader`), with
  :func:`signable_representation` equal to the body bytes Haskell wrote;
* verify the issuer's KES signature over :func:`signable_representation`
  with the OCert hot key at ``kesPeriod slot - c_0``, and the OCert cold
  signature over ``ocertToSignable``;
* verify both VRF proofs, each over its own seed: ``mkSeed seedEta slot
  eta_0`` for ``bheaderEta`` and ``mkSeed seedL slot eta_0`` for ``bheaderL``,
  where ``eta_0`` is the epoch-0 nonce, the Blake2b-256 of the Shelley genesis
  file (the ``ShelleyGenesisHash`` of the preview node config); the proof's
  output must be the certified output.

Haskell accepted every one of these headers, so each check is a verdict it
has already given. The chain is followed too: each ``bheaderPrev`` is the
previous header's hash, and the first header's is ``GenesisHash``.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.crypto.vrf import vrf_proof_to_hash, vrf_verify
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, Nonce
from vibe.cardano.protocol.praos.header import kes_period
from vibe.cardano.protocol.tpraos.header import (
    SEED_ETA,
    SEED_L,
    BHeader,
    bh_hash,
    bnonce,
    decode_bheader,
    header_size,
    mk_bheader,
    mk_seed,
    prev_hash_to_nonce,
    signable_representation,
)

from . import header_corpus as hc

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

CONFIG = hc.REPO / "infra/preview-deploy/haskell-preview/config"
GENESIS_BYTES = (CONFIG / "shelley-genesis.json").read_bytes()
GENESIS = json.loads(GENESIS_BYTES)
SLOTS_PER_KES_PERIOD = GENESIS["slotsPerKESPeriod"]
ETA_0 = Nonce(hashlib.blake2b(GENESIS_BYTES, digest_size=32).digest())
ALONZO = ERA_PROT_VER_LOW["Alonzo"]
README_SHA256 = {
    "00000.chunk": "71af78dae598df2f275e432100d70cb966b4f3b5c324236d7351f822d13f6354",
    "00000.secondary": "c433bdd5b44dbf5386c2bfe753bdc99abc94e44a54eb1c04a5e47dc0476c531a",
    "00001.chunk": "21603c290a4d7409f37aabb8777e41bbf3a39397a8ab03514bd6fb4e33790dd2",
    "00001.secondary": "1a7661d71ec20bd43e3cb3f52b8184321e9a0d97a495d3a9531db1f6d844cabd",
}


def test_fixtures_are_haskells() -> None:
    """The chunks are the README's (a changed fixture fails here, not silently)."""
    readme = (hc.IMMUTABLE / "README.md").read_text()
    for name, digest in README_SHA256.items():
        assert f"{digest}  {name}" in readme
        assert hashlib.sha256((hc.IMMUTABLE / name).read_bytes()).hexdigest() == digest


def test_epoch_nonce_is_the_genesis_hash() -> None:
    """``eta_0`` is the hash of the genesis file the preview node runs with."""
    config = json.loads((CONFIG / "config.json").read_text())
    expected = config["Configuration"]["Protocol"]["ShelleyGenesisHash"]
    assert ETA_0.hash is not None and ETA_0.hash.hex() == expected


def _check(h: BHeader, raw: bytes) -> None:
    body = h.body
    # Haskell wrote these canonically: the KES message is the body slice, and
    # vibe's encoder rebuilds the header byte for byte.
    body_raw, _ = hc.items(raw)
    msg = signable_representation(body)
    assert msg == body_raw
    assert mk_bheader(body, h.sig) == h
    oc = body.ocert
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - oc.kes_period
    assert kes_verify(oc.vk_hot, CARDANO_KES_DEPTH, t, h.sig, msg)
    assert not kes_verify(oc.vk_hot, CARDANO_KES_DEPTH, t + 1, h.sig, msg)
    assert verify_ocert_cold_sig(body.issuer_vk, oc)
    for cert, uc in ((body.eta, SEED_ETA), (body.leader, SEED_L)):
        assert vrf_proof_to_hash(cert.proof) == cert.output
        assert vrf_verify(body.vrf_vk, cert.proof, mk_seed(uc, body.slot_no, ETA_0)) == cert.output
    # The two seeds differ, so the two proofs are not interchangeable.
    assert vrf_verify(body.vrf_vk, body.eta.proof, mk_seed(SEED_L, body.slot_no, ETA_0)) is None


@pytest.mark.parametrize("chunk", [0, 1])
def test_immutable_db_chunk(chunk: int) -> None:
    """Every header of a Haskell-written chunk hashes to its secondary-index hash."""
    entries = hc.chunk_headers(chunk)
    assert len(entries) == 216
    prev = None
    for i, (raw, index_hash, size) in enumerate(entries):
        h = decode_full(ALONZO, "BHeader", decode_bheader, raw)
        assert bh_hash(h) == index_hash
        assert header_size(h) == size
        if chunk == 0 and i == 0:
            assert h.body.prev_hash is None  # GenesisHash: the first block of preview
            assert prev_hash_to_nonce(h.body.prev_hash) == NEUTRAL_NONCE
        elif prev is not None:
            assert h.body.prev_hash == prev
        prev = bh_hash(h)
        _check(h, raw)


def test_chunks_are_consecutive() -> None:
    """Chunk 00001's first header points at chunk 00000's last."""
    last = hc.chunk_headers(0)[-1]
    first = hc.chunk_headers(1)[0]
    h = decode_full(ALONZO, "BHeader", decode_bheader, first[0])
    assert h.body.prev_hash == last[1]
    assert prev_hash_to_nonce(h.body.prev_hash) == Nonce(last[1])


def test_bnonce_is_the_hash_of_the_eta_output() -> None:
    """``bnonce = mkNonceFromOutputVRF . certifiedOutput . bheaderEta`` (BlockHeader.hs:467-469)."""
    raw = hc.chunk_headers(0)[1][0]
    body = decode_full(ALONZO, "BHeader", decode_bheader, raw).body
    assert bnonce(body) == Nonce(hashlib.blake2b(body.eta.output, digest_size=32).digest())
    assert bnonce(body) != Nonce(hashlib.blake2b(body.leader.output, digest_size=32).digest())


def test_mk_seed() -> None:
    """``mkSeed`` (BlockHeader.hs:414-435): hash of slot and nonce, XOR the constant."""
    plain = hashlib.blake2b((7).to_bytes(8, "big") + ETA_0.hash, digest_size=32).digest()  # type: ignore[operator]
    assert mk_seed(NEUTRAL_NONCE, 7, ETA_0) == plain
    assert SEED_ETA.hash is not None
    assert mk_seed(SEED_ETA, 7, ETA_0) == bytes(a ^ b for a, b in zip(plain, SEED_ETA.hash))
    empty = hashlib.blake2b((7).to_bytes(8, "big"), digest_size=32).digest()
    assert mk_seed(NEUTRAL_NONCE, 7, NEUTRAL_NONCE) == empty
    assert SEED_ETA == Nonce(hashlib.blake2b((0).to_bytes(8, "big"), digest_size=32).digest())
    assert SEED_L == Nonce(hashlib.blake2b((1).to_bytes(8, "big"), digest_size=32).digest())
    with pytest.raises(ValueError):
        mk_seed(SEED_L, -1, ETA_0)


def test_tampered_header_fails() -> None:
    """One flipped bit in the body or in a VRF proof fails its check."""
    raw = hc.chunk_headers(0)[1][0]
    h = decode_full(ALONZO, "BHeader", decode_bheader, raw)
    body = h.body
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - body.ocert.kes_period
    msg = bytearray(signable_representation(body))
    msg[-1] ^= 1
    assert not kes_verify(body.ocert.vk_hot, CARDANO_KES_DEPTH, t, h.sig, bytes(msg))
    proof = bytes([body.leader.proof[0] ^ 1]) + body.leader.proof[1:]
    assert vrf_verify(body.vrf_vk, proof, mk_seed(SEED_L, body.slot_no, ETA_0)) is None
