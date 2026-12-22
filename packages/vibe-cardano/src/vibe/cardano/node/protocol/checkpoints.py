"""The checkpoints file: read, hash-check and decode it.

Mirrors ``Cardano.Node.Protocol.Checkpoints``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Checkpoints.hs,
cited as ``Checkpoints.hs``). Only the reading is here: enforcing the
checkpoints during chain selection (``CheckpointsMap`` in the header
validation of ouroboros-consensus) is out of scope for the node-config module
and is not done (gap: checkpoint enforcement, docs/specs/gap-analysis.md).

Moves to M7.3.7: the hash check, with the genesis hash checks (plan §2.3 #10).
"""

from __future__ import annotations

import binascii
import hashlib
import json
from collections import Counter
from dataclasses import dataclass

from vibe.cardano.node.configuration import NodeCheckpointsConfiguration

__all__ = [
    "CheckpointsDecodeError",
    "CheckpointsHashMismatch",
    "CheckpointsReadError",
    "CheckpointsReadFileError",
    "read_checkpoints_map",
]

# HeaderHash (CardanoBlock StandardCrypto) is a 32-byte blake2b-256 hash.
_HEADER_HASH_SIZE = 32


class CheckpointsReadError(Exception):
    """Haskell: ``CheckpointsReadError`` (Checkpoints.hs:31-40)."""


@dataclass(eq=False)
class CheckpointsReadFileError(CheckpointsReadError):
    path: str
    error: OSError

    def __str__(self) -> str:
        return (
            f"There was an error reading the checkpoints file: {self.path!r} Error: {self.error}"
        )


@dataclass(eq=False)
class CheckpointsHashMismatch(CheckpointsReadError):
    """Actual, then expected (Checkpoints.hs:33-38)."""

    path: str
    actual: bytes
    expected: bytes

    def __str__(self) -> str:
        return (
            f"Hash mismatch for checkpoints file {self.path!r}: the actual hash is "
            f"{self.actual.hex()}, but the expected hash given in the node configuration "
            f"file is {self.expected.hex()}"
        )


@dataclass(eq=False)
class CheckpointsDecodeError(CheckpointsReadError):
    path: str
    message: str

    def __str__(self) -> str:
        return (
            f"There was an error parsing the checkpoints file: {self.path!r} Error: {self.message}"
        )


def _decode_checkpoints(content: bytes) -> dict[int, bytes]:
    """``FromJSON WrapCheckpointsMap`` (Checkpoints.hs:81-110):
    ``{"checkpoints": [{"blockNo": n, "hash": hex}, ...]}``, hashes of header-hash
    size, no block number twice.
    """
    obj = json.loads(content)
    if not isinstance(obj, dict):
        raise ValueError("expected an object (CheckpointsMap)")
    checkpoint_list = obj.get("checkpoints")
    if not isinstance(checkpoint_list, list):
        raise ValueError('key "checkpoints" not found or not an array')
    checkpoints: list[tuple[int, bytes]] = []
    for c in checkpoint_list:
        if not isinstance(c, dict):
            raise ValueError("expected an object for a checkpoint")
        bno, text = c.get("blockNo"), c.get("hash")
        if isinstance(bno, bool) or not isinstance(bno, int) or bno < 0:
            raise ValueError(f"blockNo is not a block number: {bno!r}")
        if not isinstance(text, str):
            raise ValueError(f"hash is not a string: {text!r}")
        try:
            raw = binascii.unhexlify(text)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"Invalid base16 for {text}: {exc}") from exc
        if len(raw) != _HEADER_HASH_SIZE:
            raise ValueError(f"Invalid hash size for {text}")
        checkpoints.append((bno, raw))
    duplicates = sorted(b for b, n in Counter(b for b, _ in checkpoints).items() if n > 1)
    if duplicates:
        raise ValueError(f"Duplicate checkpoints for block numbers {duplicates}")
    return dict(checkpoints)


def read_checkpoints_map(config: NodeCheckpointsConfiguration) -> dict[int, bytes]:
    """Read the checkpoints file named in the configuration.

    No file gives the empty map. Otherwise the blake2b-256 of the file bytes must
    equal ``CheckpointsFileHash`` when one is given, and the file must decode.

    Haskell: ``readCheckpointsMap`` (Checkpoints.hs:56-79).
    """
    path = config.checkpoints_file
    if path is None:
        return {}
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        raise CheckpointsReadFileError(path, exc) from exc
    actual = hashlib.blake2b(content, digest_size=32).digest()
    expected = config.checkpoints_file_hash
    if expected is not None and actual != expected:
        raise CheckpointsHashMismatch(path, actual, expected)
    try:
        return _decode_checkpoints(content)
    except ValueError as exc:
        raise CheckpointsDecodeError(path, str(exc)) from exc
