"""KES Haskell-compatibility conformance tests (VNODE-417).

These tests load a *Haskell-generated* (cardano-cli) Sum6KES key and exercise
the deserialize -> evolve -> sign -> verify path. This is the only way to catch
seed-expansion divergence: a roundtrip through our own ``kes_keygen_from_seed``
would be self-consistent regardless of whether the expansion matches Haskell.

Root cause (VNODE-417): ``kes_keygen_from_seed`` derived child seeds with a
``person=b"KES-L"/"KES-R"`` Blake2b personalization, but Haskell's ``expandSeed``
(``Cardano.Crypto.KES.Sum``) uses ``Blake2b(0x01 || seed)`` / ``Blake2b(0x02 || seed)``.
On deserialize, every *inactive* subtree is regenerated from its stored seed, so
the wrong expansion produced subtrees whose VKs did not chain to the committed
root hash -> every signature at period > 0 failed ``InvalidKesSignatureOCERT``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.crypto.kes import (
    CARDANO_KES_DEPTH,
    kes_derive_vk,
    kes_sign,
    kes_update,
    kes_verify,
)
from vibe.cardano.crypto.kes_serialization import deserialize_kes_sk

_FIXTURES = Path(__file__).parent / "fixtures" / "kes"


def _load_cbor_hex_payload(path: Path) -> bytes:
    """Extract the raw payload from a cardano-cli text-envelope key file."""
    hexs = json.loads(path.read_text())["cborHex"]
    raw = bytes.fromhex(hexs)
    # Strip the CBOR byte-string header (major type 2). Length is encoded
    # inline (<24), in 1 byte (0x58), or 2 bytes (0x59).
    first = raw[0]
    if first == 0x58:
        return raw[2:]
    if first == 0x59:
        return raw[3:]
    return raw[1:]


@pytest.fixture
def haskell_kes_key() -> tuple[bytes, bytes]:
    """(608-byte skey payload, 32-byte root vk) from the throwaway cardano-cli key."""
    skey = _load_cbor_hex_payload(_FIXTURES / "throwaway.kes.skey")
    vkey = _load_cbor_hex_payload(_FIXTURES / "throwaway.kes.vkey")
    assert len(skey) == 608, f"expected 608-byte depth-6 skey, got {len(skey)}"
    assert len(vkey) == 32, f"expected 32-byte root vk, got {len(vkey)}"
    return skey, vkey


def test_deserialized_root_vk_matches(haskell_kes_key: tuple[bytes, bytes]) -> None:
    """Deserialized key's derived root VK must equal the registered VK."""
    skey, root_vk = haskell_kes_key
    sk = deserialize_kes_sk(skey, CARDANO_KES_DEPTH)
    assert kes_derive_vk(sk) == root_vk


@pytest.mark.parametrize("period", [0, 1, 31, 32, 39, 61])
def test_sign_verify_across_periods(
    haskell_kes_key: tuple[bytes, bytes], period: int
) -> None:
    """Sign/verify must succeed at every period for a Haskell-generated key.

    Periods >= 32 (right subtree) and any period > 0 (which navigates through a
    regenerated inactive sibling) are the ones that fail when the seed expansion
    diverges from Haskell. Period 39 is where our preview pool actually sits.
    """
    skey, root_vk = haskell_kes_key
    sk = deserialize_kes_sk(skey, CARDANO_KES_DEPTH)

    # Evolve from 0 up to `period`, mirroring forge_loop's evolution loop.
    for p in range(period):
        evolved = kes_update(sk, p)
        assert evolved is not None, f"KES key unexpectedly exhausted at period {p}"
        sk = evolved

    msg = b"vibe-node KES conformance test message"
    sig = kes_sign(sk, period, msg)
    assert kes_verify(root_vk, CARDANO_KES_DEPTH, period, sig, msg), (
        f"KES signature failed verification at period {period} "
        f"(Haskell-generated key) — seed expansion likely diverges from "
        f"Cardano.Crypto.KES.Sum.expandSeed (VNODE-417)"
    )
