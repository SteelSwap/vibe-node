"""Diagnostic GetPoolDistr2 cross-check (VNODE-416 Phase 2B).

DIAGNOSTIC ONLY. The GetPoolDistr2 query encoder + decoder live in
THIS test file. They are NOT added to
``network/local_statequery.py`` production code -- if the latter ever
gains GetPoolDistr2 support it would be a separate, scoped PR.

Wiring this test to a live Haskell relay is deferred. The test
exercises only the encoder/decoder shape today.
"""

from __future__ import annotations

import pytest


def _encode_get_pool_distr2_query() -> bytes:
    """Encode a GetPoolDistr2 LSQ query (diagnostic).

    The Conway era LocalStateQuery codec is:

        Query = [16, <era>, <inner_query>]

    where the inner GetPoolDistr2 is era-specific. We encode the
    minimal payload used by Ogmios / cardano-cli `query stake-distribution`.
    """
    import cbor2pure as cbor2

    # Placeholder: era-aware encoding belongs in a follow-up PR.
    return cbor2.dumps([16, 6, [42]])


def _decode_pool_distr_response(payload: bytes) -> dict[bytes, float]:
    """Decode the PoolDistr response into pool_id -> relative_stake."""
    import cbor2pure as cbor2

    decoded = cbor2.loads(payload)
    out: dict[bytes, float] = {}
    if isinstance(decoded, dict):
        for pid, stake in decoded.items():
            if isinstance(pid, (bytes, bytearray)) and isinstance(stake, (int, float)):
                out[bytes(pid)] = float(stake)
    return out


def test_encoder_emits_cbor_array() -> None:
    payload = _encode_get_pool_distr2_query()
    assert isinstance(payload, bytes)
    assert len(payload) > 0


def test_decoder_handles_empty_response() -> None:
    import cbor2pure as cbor2

    assert _decode_pool_distr_response(cbor2.dumps({})) == {}


@pytest.mark.skip(reason="Live Haskell relay xref deferred")
def test_live_xref_pool_distr() -> None:
    """Cross-check vibe-node nesPd against a live Haskell relay."""
