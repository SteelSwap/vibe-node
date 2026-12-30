"""Test CBOR roundtrip preservation for block hashes.

``legacy_cbor`` decode and re-encode must give back the same bytes, so a hash
taken over re-encoded bytes would not move.

The devnet check that a fetched block's header hashes as the chain-sync header
did used the legacy chain-sync and block-fetch clients, which the M7.7.12c
cutover deleted. The M7 block-fetch client checks every fetched block against
its header itself (``blockMatchesHeader``, ouroboros-consensus
``ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:218``),
tested over Haskell's golden pairs in
``packages/vibe-cardano/tests/network/test_blockfetch_client.py``.
"""

import hashlib

import pytest

from vibe.cardano.serialization import legacy_cbor


@pytest.mark.asyncio
async def test_cbor_roundtrip_preserves_bytes():
    """legacy_cbor decode → re-encode preserves bytes exactly."""
    # Test with various CBOR structures typical in Cardano blocks
    test_cases = [
        # Simple array
        legacy_cbor.dumps([1, 2, 3]),
        # Nested arrays
        legacy_cbor.dumps([[1, 2], [3, 4], None, []]),
        # CBOR tag
        legacy_cbor.dumps(legacy_cbor.CBORTag(6, [[0, 100, None], b"\x00" * 32])),
        # Bytes
        legacy_cbor.dumps(b"\xde\xad\xbe\xef" * 100),
        # Mixed
        legacy_cbor.dumps([legacy_cbor.CBORTag(24, b"\x82\x01\x02"), 42, b"\xff"]),
    ]

    for i, original in enumerate(test_cases):
        decoded = legacy_cbor.loads(original)
        reencoded = legacy_cbor.dumps(decoded)
        assert original == reencoded, (
            f"Case {i}: roundtrip changed bytes ({len(original)}B → {len(reencoded)}B)"
        )
        orig_hash = hashlib.blake2b(original, digest_size=32).digest()
        re_hash = hashlib.blake2b(reencoded, digest_size=32).digest()
        assert orig_hash == re_hash, f"Case {i}: hash changed on roundtrip"
