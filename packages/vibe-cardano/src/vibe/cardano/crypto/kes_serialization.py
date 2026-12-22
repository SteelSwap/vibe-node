"""KES sign-key serialization: Haskell's raw ``SignKeyKES`` byte format.

The format of cardano-cli's ``KesSigningKey_ed25519_kes_2^6`` files (inside their
CBOR byte string) and of Haskell's ``rawSerialiseSignKeyKES`` /
``rawDeserialiseSignKeyKES`` for ``Sum6KES Ed25519DSIGN Blake2b_256``:

    SingleKES:  seed(32)                                     (Single.hs:176-180)
    SumKES:     sk(d-1) || r_1(32) || vk_0(32) || vk_1(32)   (Sum.hs:277-311)

so size(0) = 32 and size(d) = size(d-1) + 96: 608 bytes at depth 6. The layout is
the in-memory ``KesSecretKey`` field by field (see ``kes.py``), so both directions
are plain concatenation and slicing; deserialization performs no consistency check,
exactly like Haskell (a wrong key simply produces signatures that do not verify).

Haskell references:
    * ``rawSerialiseSignKeyKES`` / ``rawDeserialiseSignKeyKESWith`` in
      ``Cardano.Crypto.KES.Sum`` (Sum.hs:277-311) and ``Cardano.Crypto.KES.Single``
      (Single.hs:176-180)
    * ``SignKeySizeKES`` (Sum.hs:204-208)
"""

from __future__ import annotations

from .kes import HASH_SIZE, SEED_SIZE, KesSecretKey


def kes_sk_serialized_size(depth: int) -> int:
    """``SignKeySizeKES`` at ``depth``: 32 + 96 * depth bytes (Sum.hs:204-208)."""
    return SEED_SIZE + depth * (SEED_SIZE + 2 * HASH_SIZE)


def serialize_kes_sk(sk: KesSecretKey) -> bytes:
    """``rawSerialiseSignKeyKES``: the key's fields concatenated (Sum.hs:277-288).

    Raises:
        ValueError: If a leaf seed has been forgotten.
    """
    if sk.depth == 0:
        if sk.seed is None:
            raise ValueError("Cannot serialize a forgotten KES leaf key")
        return sk.seed
    assert sk.sk is not None and sk.r1 is not None
    assert sk.vk0 is not None and sk.vk1 is not None
    return serialize_kes_sk(sk.sk) + sk.r1 + sk.vk0 + sk.vk1


def deserialize_kes_sk(data: bytes, depth: int) -> KesSecretKey:
    """``rawDeserialiseSignKeyKES``: slice the fields back out (Sum.hs:290-311).

    Raises:
        ValueError: If ``data`` is not exactly ``kes_sk_serialized_size(depth)`` bytes
            (Haskell returns ``Nothing``).
    """
    expected = kes_sk_serialized_size(depth)
    if len(data) != expected:
        raise ValueError(
            f"KES sign key must be {expected} bytes for depth {depth}, got {len(data)}"
        )
    return _deserialize(bytes(data), depth)


def _deserialize(data: bytes, depth: int) -> KesSecretKey:
    if depth == 0:
        return KesSecretKey(depth=0, seed=data)
    off_r = kes_sk_serialized_size(depth - 1)
    off_vk0 = off_r + SEED_SIZE
    off_vk1 = off_vk0 + HASH_SIZE
    return KesSecretKey(
        depth=depth,
        sk=_deserialize(data[:off_r], depth - 1),
        r1=data[off_r:off_vk0],
        vk0=data[off_vk0:off_vk1],
        vk1=data[off_vk1:],
    )
