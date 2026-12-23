"""Empirical Conway header decoder regression test.

Two real adjacent Conway-era blocks captured from a live preview-sync ImmutableDB
(epoch_size=86400). Block A = block_number 4361117 @ slot 114267139; Block B =
block_number 4361118 @ slot 114267149. They are direct neighbors on the preview
chain; B.prev_hash MUST equal A.block_hash, and neither block's prev_hash may
equal its own block_hash.

Goal: prove that ``_decode_header_body_babbage`` (the Conway code path, since
Conway shares the CDDL with Babbage) extracts:
  - ``prev_hash`` from ``header_body[2]`` correctly (not swapped with another field)
  - the canonical block_hash via Blake2b-256(header_cbor)

If this test ever fails, the field index in the decoder is wrong — the
decoder is "swapping" prev_hash with another field, which would corrupt the
Praos nonce/labNonce update path that consumes ``BlockHeader.prev_hash``.
"""

from __future__ import annotations

import base64

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.serialization.block import decode_block_header

# Real adjacent Conway blocks pulled from preview ImmutableDB on 2026-06-07.
# Captured from container `preview-sync-vibe-node-1` at /data/immutable.
_A_CBOR_B64 = (
    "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"
    "Czno"
    "k/6UuwFCbEYtg5/4O9k/cy2AMPtbPIF8/uBm5BnthqMGeUJlVXQPoIA="
)

_B_CBOR_B64 = (
    "ggeFgooaAEKLnhoGz5QNWCCrpOMx/5TlqIcbtJ0jtWSaLjrHDRgQgGtc0l8InLytUFgg"
    "YakczznD5onHJPMvMieUTUqMlTfjjp505jBe48hlK1xYIC9lYbhfD/rXp0FrgRAyWa0p"
    "bVtvnanpEZt7GHnIgjS9glhAfqK6TCNd0tg0IQSHsH6WAiBD8RauvJ2orLuj0bmw4Cnu"
    "Uq+VaEF0TIrWA+4FBEaNf+3j58lHYV6m9S75bXgQ9FhQZy1PgLx54aJDONb0h7M3A10f"
    "3Hg2NFeam9waxOqNHwD/TtbhZRuEjE4StuMqV6C1FVJT7aisu+TqY6Kqb3prLhMhouzu"
    "fxKclBw5oGVvhAcZAyVYIJG7nUbYGheY0oryI88QdzamqjUUj1AaPGzmCkLDvUmahFgg"
    "oj9yZV2Xa+hS2r3Mp/chewTAyIG8CC+JngPf7EHK+fEBGQNkWEBXLVS0W2m8B4zMO8/Y"
    "1LC+3dAB9WUd4CnbdruVQ5x+pN0YLteY/lOFuQCCQSd5TsyJMRRDuvdYYYPjzv+6pfAL"
    "ggsAWQHAQu7NH5DUQpPRZQ6ecYurOS0sh1my2Mg8HeRiQJxJhjvM0KTxCdlNVFbrsvPS"
    "x55NY2fe1slFmvuqJW2+LhLGBHMX++W5PjMJqo3cu/kqV12bVVxm2o7/clVPwuLgcvAw"
    "pCaahjFUUTM0J6/qzWgfBNBMK7AGANdlKmG+6/qv0Cfwi6kMJQgZKUYhdK3H9yxHeP3j"
    "u7mNmVfLCypx6T5bYngou8rwAzrROjxV8HUI4aOZUz/TIXN44+ZTzgHTJlZ5NXOYBfVK"
    "0dVLD4HAZsQbDhxo72poi1LOGfGVMhQRev24N8yXpEHN53sRCl5b5nMdeEa91F0Jhek+"
    "oVRVV5dbK90SOhB/I9DdUVOPMCnksD8x11KlD2rERX9qVzmZy+pr9B88Wa60lSDbzrms"
    "JqsUMbOTq+VPRnoqfJKIh75KMAC4yeemtG9GcG5z5bG390HPZgguzL4AXnJyRLW/47G4"
    "rQt9G6oS6wqj7ktc7SDaZYnFZPFGWpX6VwtfxxgbWManFev4rfsTROTS0eroW+gEbNKC"
    "ajDfB4WbEP6oSzQM0Vzw0akTvQywvNx/ZN2ilGE3yEhAKFq/uGqTS9dogv9UtoGqAIOC"
    "WCBG6boqhwQyj/M3miGnNdWI3nlDFw9IXokKiN56/dP/+gKCWCBG6boqhwQyj/M3miGn"
    "NdWI3nlDFw9IXokKiN56/dP/+gCCWCAyE22vhByM4SmCC8lTWjIdsmGDsdZNeGMz+4cB"
    "5jCuMAYBgqMAWB1wT69h2Z/ofW8cSuNG+ASmuYJICKBAR72Eb7HqXwGCGgBbjYCjWBxZ"
    "HSR6n+afF7vScOjKlgV7wDAFx57jhOSnAToYoUABWBx3JsZ+CW5g/yR1feDsCnjGWc5z"
    "ybEumN99L9osoUABWByRnUwslFUBYok0GxoU3t9pdoevMXURcNVqMUZuoUV0SVVTRBsA"
    "A3oLOUfNlQKCAdgYR58AAAAAAP+CWDkA+XzPT+OEF05j8iUKPEph+FERLtC5PK62qoQw"
    "jpXY/spRJYjhqVTuWorivv8y6jYFkL5pS1Bl2FgbAAAAAXtdIsgCGgAGwk4DGgbPlS8I"
    "GgbPlAMLWCCMiyu8nCqE9rlOTQ1fc0a7MhaMHqoPbfKp3BuwfPWwLg2BglggMhNtr4Qc"
    "jOEpggvJU1oyHbJhg7HWTXhjM/uHAeYwrjAGEIJYOQD5fM9P44QXTmPyJQo8SmH4UREu"
    "0Lk8rraqhDCOldj+ylEliOGpVO5aiuK+/zLqNgWQvmlLUGXYWBsAAAABe1nBoREaAAoj"
    "dRKEglggxXWCiokFa6e1pmgsNmMO+6JzecRZNNvZuaoi7TDu/M0AglggxXWCiokFa6e1"
    "pmgsNmMO+6JzecRZNNvZuaoi7TDu/M0BglggRum6KocEMo/zN5ohpzXViN55QxcPSF6J"
    "Cojeev3T//oBglggsv8SsVLHI8BQYb3mHbvTcUlVWc+pV4U6v/LOdGCBhacAgaIAgYJY"
    "IG4pDKksJITACVXs9PbC5TniIjNlhyogGLoc92GqNoPIWEAzhl12F9wdw2VF+nZROKWC"
    "nxADvH5SDvCSVZMuS4Rv/nIa1NRnieh7sA+7DsHWk/iK6slrV/X5CXkht2sv6XcGBYKE"
    "AAHYeYCCGgAI7a0aDPuHJoQAAth5gIIaAAO0mBoE3d/QoIA="
)

# Known expected hashes (from ImmutableDB secondary index keys at capture time).
_A_HASH_HEX = "aba4e331ff94e5a8871bb49d23b5649a2e3ac70d1810806b5cd25f089cbcad50"
_B_HASH_HEX = "547dfc6bb9297f9bcdc26a1e13381b278cbb5154e7a432ff97d74a9bf7036a1f"


@pytest.fixture
def block_a_cbor() -> bytes:
    return base64.b64decode(_A_CBOR_B64)


@pytest.fixture
def block_b_cbor() -> bytes:
    return base64.b64decode(_B_CBOR_B64)


def test_conway_header_decode_links_correctly(block_a_cbor: bytes, block_b_cbor: bytes) -> None:
    """Adjacent Conway blocks: B.prev_hash == A.block_hash; no self-loops."""
    hdr_a = decode_block_header(block_a_cbor)
    hdr_b = decode_block_header(block_b_cbor)

    # Sanity: Conway era and expected block numbers.
    assert hdr_a.era == CardanoEra.CONWAY, f"block A should be Conway, got era={hdr_a.era}"
    assert hdr_b.era == CardanoEra.CONWAY, f"block B should be Conway, got era={hdr_b.era}"
    assert hdr_b.block_number == hdr_a.block_number + 1, (
        f"fixtures should be adjacent by block_number, got A={hdr_a.block_number} "
        f"B={hdr_b.block_number}"
    )

    # Computed block_hash matches the canonical hash captured at fixture time.
    assert hdr_a.hash.hex() == _A_HASH_HEX, (
        f"A.block_hash mismatch: {hdr_a.hash.hex()} != {_A_HASH_HEX}"
    )
    assert hdr_b.hash.hex() == _B_HASH_HEX, (
        f"B.block_hash mismatch: {hdr_b.hash.hex()} != {_B_HASH_HEX}"
    )

    # A block's prev_hash must NOT equal its own block_hash. If the decoder
    # accidentally read the wrong field index (e.g., block_body_hash instead
    # of prev_hash), this would not catch every swap — but a swap that
    # places block_hash-equivalent bytes into prev_hash WOULD show up here.
    assert hdr_a.prev_hash != hdr_a.hash, "A.prev_hash == A.block_hash (self-loop)"
    assert hdr_b.prev_hash != hdr_b.hash, "B.prev_hash == B.block_hash (self-loop)"

    # The decisive check: B.prev_hash MUST equal A.block_hash.
    # If the decoder mis-assigns header_body[2] to anything other than the
    # CDDL-defined prev_hash field, this assertion fails — and that's the
    # bug. The check holds on real chain data because the chain is well-formed.
    assert hdr_b.prev_hash == hdr_a.hash, (
        f"chain linkage broken: B.prev_hash={hdr_b.prev_hash.hex() if hdr_b.prev_hash else None} "
        f"!= A.block_hash={hdr_a.hash.hex()} — decoder mis-assigned prev_hash field"
    )
