"""``Cardano.Chain.Common.Merkle``: the root of the Byron transaction Merkle tree.

Only the root of a tree built from decoded (annotated) items is needed: the
block's ``TxProof`` holds ``mtRoot (mkMerkleTreeDecoded txs)``
(``recoverTxProof``, :mod:`vibe.cardano.ledger.eras.byron.chain.block.validation`).
The tree nodes are not kept; the root is computed with the same splits.

Haskell (``M`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Common/Merkle.hs):

* ``mkRoot`` (M:94-100): Blake2b-256 of ``0x01 <> left root <> right root``;
* ``emptyHash`` (M:102-103): Blake2b-256 of the empty string;
* ``mkMerkleTreeDecoded`` (M:147-148) and ``mkMerkleTree'`` (M:150-161): an
  empty list is ``MerkleEmpty``; otherwise ``go len xs`` is the leaf of a
  one-item list and else ``mkBranch (go i l) (go (len - i) r)`` with
  ``i = powerOfTwo len`` and ``(l, r) = splitAt i xs``;
* ``powerOfTwo`` (M:169-185): the largest power of two strictly below ``n``
  (``powerOfTwo 64 == 32``, ``powerOfTwo 65 == 64``, the doc examples);
* ``mtRoot`` (M:188-190): ``emptyHash`` for ``MerkleEmpty``, else the root node's;
* ``mkLeafDecoded`` (M:227-233): Blake2b-256 of ``0x00 <> the item's bytes``
  (``hashDecoded`` of the annotation with the tag prepended);
* ``mkBranch`` (M:235-238): the ``mkRoot`` of the two children's roots.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

__all__ = [
    "empty_hash",
    "merkle_root_decoded",
    "mk_leaf_decoded",
    "mk_root",
    "power_of_two",
]


def _blake2b_256(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def mk_root(a: bytes, b: bytes) -> bytes:
    """``mkRoot a b = hashRaw (word8 1 <> a <> b)`` (M:94-100)."""
    return _blake2b_256(b"\x01" + a + b)


def empty_hash() -> bytes:
    """``emptyHash = MerkleRoot (hashRaw mempty)`` (M:102-103)."""
    return _blake2b_256(b"")


def mk_leaf_decoded(item_bytes: bytes) -> bytes:
    """The root of ``mkLeafDecoded a``: ``hashDecoded`` of ``0x00 <> annotation a`` (M:227-233)."""
    return _blake2b_256(b"\x00" + item_bytes)


def power_of_two(n: int) -> int:
    """``powerOfTwo`` (M:169-185): ``n >> 1`` for a power of two, else the
    highest set bit of ``n`` (clearing the lowest set bit until one is left).
    """
    if n & (n - 1) == 0:
        return n >> 1
    w = n
    while w & (w - 1) != 0:
        w &= w - 1
    return w


def _go(items: Sequence[bytes]) -> bytes:
    # mkMerkleTree' go (M:156-161); len(items) is ``len``, always >= 1 here
    if len(items) == 1:
        return mk_leaf_decoded(items[0])
    i = power_of_two(len(items))
    return mk_root(_go(items[:i]), _go(items[i:]))


def merkle_root_decoded(items: Sequence[bytes]) -> bytes:
    """``mtRoot (mkMerkleTreeDecoded items)`` (M:147-161, 188-190), each item its annotation bytes."""
    if not items:
        return empty_hash()
    return _go(items)
