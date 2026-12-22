"""Shelley-family protocol setup: leader credentials and genesis reading.

Mirrors ``Cardano.Node.Protocol.Shelley``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Protocol/Shelley.hs, cited
as ``Shelley.hs``).

* :func:`read_leader_credentials` is M7.2.9's (plan §2.3 #5): it reads the
  ``--shelley-kes-key``, ``--shelley-vrf-key`` and
  ``--shelley-operational-certificate`` files (and the bulk credentials file)
  with the key and opcert decoders from ``vibe.cardano.crypto``, and **never
  fabricates** a credential: a missing or unreadable file is an error, as in
  Haskell.
* The genesis readers (:func:`read_genesis_any`,
  :func:`check_expected_genesis_hash`, :func:`genesis_hash_to_praos_nonce`)
  belong to M7.3.7 (plan §2.3 #10). M7.2.9 filled them in with only what
  startup needs to refuse a mismatched genesis file: the read, the
  blake2b-256 file-byte hash check and a caller-supplied decoder. M7.3.7
  passes its typed genesis decoders (``VC/ledger/eras/*/genesis.py``) as
  ``decode`` and takes these functions over.

Not mirrored: ``mkSomeConsensusProtocolShelley``, ``validateGenesis`` and
their ``ShelleyProtocolInstantiationError``/``GenesisValidationError``. The
Cardano protocol (``Cardano.Node.Protocol.Cardano``, Cardano.hs:123-188) uses
only ``readGenesis``, ``readGenesisAny``, ``readLeaderCredentials`` and
``genesisHashToPraosNonce`` from this module and never validates the Shelley
genesis, so neither may vibe.

``ExceptT e IO a`` actions raise the error types below. ``PraosCanBeLeader``
belongs to the Praos contract (m7.3.0a, ``vibe.cardano.consensus.protocol
.praos_common``) and ``Nonce`` to the ledger base types (m7.4.0a,
``vibe.cardano.ledger.core.base_types``); until those merge they are opaque
aliases here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, fields

from vibe.cardano.node.configuration import ProtocolFilepaths

__haskell_api__ = "Cardano.Node.Protocol.Shelley"

__all__ = [
    "CredentialsReadError",
    "EnvelopeParseError",
    "FileError",
    "GenesisDecodeError",
    "GenesisHashMismatch",
    "GenesisReadError",
    "GenesisReadFileError",
    "KESKeyNotSpecified",
    "MismatchedKesKey",
    "OCertNotSpecified",
    "PraosLeaderCredentialsError",
    "ShelleyLeaderCredentials",
    "VRFKeyNotSpecified",
    "check_expected_genesis_hash",
    "genesis_hash_to_praos_nonce",
    "read_genesis_any",
    "read_leader_credentials",
]

# Opaque until m7.3.0a / m7.4.0a land (see the module docstring).
type PraosCanBeLeader = object
type Nonce = object


@dataclass(frozen=True, slots=True)
class ShelleyLeaderCredentials:
    """One set of block-producing credentials.

    Haskell: ``Ouroboros.Consensus.Shelley.Node.Common.ShelleyLeaderCredentials``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
    Ouroboros/Consensus/Shelley/Node/Common.hs:56-62): the
    ``PraosCanBeLeader`` (cold verification key, VRF signing key, KES
    credentials source) and a label (``"Shelley"`` from
    ``mkPraosLeaderCredentials``, Shelley.hs:271-288).
    """

    can_be_leader: PraosCanBeLeader
    label: str


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def _missing_flag_message(flag: str) -> str:
    """Haskell: ``missingFlagMessage`` (Shelley.hs:376-378)."""
    return f"To create blocks, the --{flag} must also be specified"


class _Error(Exception):
    def __post_init__(self) -> None:
        Exception.__init__(self, *(getattr(self, f.name) for f in fields(self)))  # type: ignore[arg-type]


class PraosLeaderCredentialsError(_Error):
    """Haskell: ``PraosLeaderCredentialsError`` (Shelley.hs:343-357)."""


@dataclass(eq=False)
class CredentialsReadError(PraosLeaderCredentialsError):
    """The bulk credentials file could not be read (Shelley.hs:344)."""

    path: str
    error: OSError

    def __str__(self) -> str:
        return f"There was an error reading a credentials file: {self.path!r} Error: {self.error}"


@dataclass(eq=False)
class EnvelopeParseError(PraosLeaderCredentialsError):
    """The bulk credentials file is not a list of envelope triples (Shelley.hs:345)."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"There was an error parsing a credentials envelope: {self.path!r} Error: {self.message}"


@dataclass(eq=False)
class FileError(PraosLeaderCredentialsError):
    """A text envelope could not be read or decoded (Shelley.hs:346)."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


class OCertNotSpecified(PraosLeaderCredentialsError):
    """``--shelley-operational-certificate`` missing while other credentials
    are given (Shelley.hs:349, message at :372).
    """

    def __str__(self) -> str:
        return _missing_flag_message("shelley-operational-certificate")


class VRFKeyNotSpecified(PraosLeaderCredentialsError):
    """``--shelley-vrf-key`` missing (Shelley.hs:350, message at :373)."""

    def __str__(self) -> str:
        return _missing_flag_message("shelley-vrf-key")


class KESKeyNotSpecified(PraosLeaderCredentialsError):
    """``--shelley-kes-key`` missing (Shelley.hs:351, message at :374)."""

    def __str__(self) -> str:
        return _missing_flag_message("shelley-kes-key")


@dataclass(eq=False)
class MismatchedKesKey(PraosLeaderCredentialsError):
    """The KES key is not the one the opcert certifies (Shelley.hs:352-356)."""

    kes_file: str
    cert_file: str

    def __str__(self) -> str:
        return (
            f"The KES key provided at: {self.kes_file!r} does not match the KES key "
            f"specified in the operational certificate at: {self.cert_file!r}"
        )


class GenesisReadError(_Error):
    """Haskell: ``GenesisReadError`` (Shelley.hs:315-319)."""


@dataclass(eq=False)
class GenesisReadFileError(GenesisReadError):
    """Shelley.hs:316."""

    path: str
    error: OSError

    def __str__(self) -> str:
        return f"There was an error reading the genesis file: {self.path!r} Error: {self.error}"


@dataclass(eq=False)
class GenesisHashMismatch(GenesisReadError):
    """The file's blake2b-256 differs from the ``*GenesisHash`` in
    ``config.json``: actual, then expected (Shelley.hs:317).
    """

    actual: bytes
    expected: bytes

    def __str__(self) -> str:
        return (
            f"Wrong genesis file: the actual hash is {self.actual.hex()}, but the expected "
            f"genesis hash given in the node configuration file is {self.expected.hex()}"
        )


@dataclass(eq=False)
class GenesisDecodeError(GenesisReadError):
    """Shelley.hs:318."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"There was an error parsing the genesis file: {self.path!r} Error: {self.message}"


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------


def read_leader_credentials(
    files: ProtocolFilepaths | None,
) -> list[ShelleyLeaderCredentials]:
    """Read the leader credentials named on the command line.

    ``None`` or no Shelley files gives ``[]``; all three single-pool files
    give one credential; a partial set raises :class:`OCertNotSpecified`,
    :class:`VRFKeyNotSpecified` or :class:`KESKeyNotSpecified` (checked in
    that order); the bulk file adds one credential per triple. A KES file
    whose key differs from the opcert's raises :class:`MismatchedKesKey`.

    Haskell: ``readLeaderCredentials`` (Shelley.hs:157-165) with
    ``readLeaderCredentialsSingleton`` (:167-208), ``opCertKesKeyCheck``
    (:210-227) and ``readLeaderCredentialsBulk`` (:236-269).
    """
    if files is None:
        return []
    from vibe.cardano.node.protocol._credentials import read_bulk, read_singleton

    return read_singleton(files) + read_bulk(files)


def check_expected_genesis_hash(genesis_bytes: bytes, expected: bytes | None) -> bytes:
    """blake2b-256 of the file bytes; raise :class:`GenesisHashMismatch` if it
    differs from ``expected``.

    Haskell: ``checkExpectedGenesisHash`` (Shelley.hs:140-149).
    """
    import hashlib

    actual = hashlib.blake2b(genesis_bytes, digest_size=32).digest()
    if expected is not None and actual != expected:
        raise GenesisHashMismatch(actual, expected)
    return actual


def read_genesis_any[G](
    path: str, expected: bytes | None, decode: Callable[[bytes], G]
) -> tuple[G, bytes]:
    """Read a genesis file, check its hash, decode it; return it and its hash.

    The hash is checked before the bytes are decoded, so a tampered file is a
    :class:`GenesisHashMismatch` even when it no longer decodes. ``decode``
    raising ``ValueError`` becomes :class:`GenesisDecodeError` (aeson's
    ``eitherDecodeStrict'`` failure).

    Haskell: ``readGenesisAny`` (Shelley.hs:118-138); ``readGenesis`` is the
    Shelley instance (:102-106). The mmap branch for files of 10 MB or more
    (:125-133) is a memory strategy with the same bytes, so it is not mirrored.
    """
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        raise GenesisReadFileError(path, exc) from exc
    genesis_hash = check_expected_genesis_hash(content, expected)
    try:
        genesis = decode(content)
    except ValueError as exc:
        raise GenesisDecodeError(path, str(exc)) from exc
    return genesis, genesis_hash


def genesis_hash_to_praos_nonce(genesis_hash: bytes) -> Nonce:
    """The initial Praos nonce: the Shelley genesis hash as a ``Nonce``.

    Haskell: ``genesisHashToPraosNonce`` (Shelley.hs:99-100), ``Nonce (castHash h)``.
    """
    from vibe.cardano.ledger.core.base_types import Nonce as _Nonce

    return _Nonce(genesis_hash)
