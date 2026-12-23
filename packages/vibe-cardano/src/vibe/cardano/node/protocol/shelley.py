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
    "show_io_error",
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


def show_io_error(path: str, location: str, exc: OSError) -> str:
    """GHC's ``show :: IOException`` for a failed file operation.

    ``<path>: <location>: <IOErrorType> (<strerror>)``, e.g.
    ``f.json: getFileSize:getFileStatus: does not exist (No such file or
    directory)`` (GHC ``GHC.IO.Exception``; ``errnoToIOError`` maps the errno
    to the error type). A directory opened for reading is GHC's own
    ``inappropriate type (is a directory)``.
    """
    if isinstance(exc, IsADirectoryError):
        return f"{path}: {location}: inappropriate type (is a directory)"
    kind = _IO_ERROR_TYPES.get(exc.errno or 0, "failed")
    reason = exc.strerror or str(exc)
    return f"{path}: {location}: {kind} ({reason})"


def _io_error_types() -> dict[int, str]:
    import errno

    return {
        errno.ENOENT: "does not exist",
        errno.ENOTDIR: "does not exist",
        errno.EACCES: "permission denied",
        errno.EPERM: "permission denied",
        errno.EROFS: "permission denied",
        errno.EISDIR: "inappropriate type",
        errno.EMFILE: "resource exhausted",
        errno.ENFILE: "resource exhausted",
        errno.ENOMEM: "resource exhausted",
        errno.EBUSY: "resource busy",
        errno.EINVAL: "invalid argument",
        errno.ELOOP: "invalid argument",
        errno.ENAMETOOLONG: "invalid argument",
        errno.EIO: "hardware fault",
    }


_IO_ERROR_TYPES = _io_error_types()


class GenesisReadError(_Error):
    """Haskell: ``GenesisReadError`` (Shelley.hs:315-333).

    ``haskell_show()`` is the derived ``Show`` (what the node prints inside
    ``CardanoProtocolInstantiationError (…)``); ``str()`` is ``prettyError``.
    """

    def haskell_show(self) -> str:
        raise NotImplementedError


@dataclass(eq=False)
class GenesisReadFileError(GenesisReadError):
    """Shelley.hs:316. ``io_error`` is the rendered ``IOException`` (:func:`show_io_error`)."""

    path: str
    io_error: str

    def haskell_show(self) -> str:
        from vibe.cardano.ledger.core._aeson import show_text

        return f"GenesisReadFileError {show_text(self.path)} {self.io_error}"

    def __str__(self) -> str:
        from vibe.cardano.ledger.core._aeson import show_text

        return (
            f"There was an error reading the genesis file: {show_text(self.path)} "
            f"Error: {self.io_error}"
        )


@dataclass(eq=False)
class GenesisHashMismatch(GenesisReadError):
    """The file's blake2b-256 differs from the ``*GenesisHash`` in
    ``config.json``: actual, then expected (Shelley.hs:317, message at :326-329).
    ``GenesisHash``'s ``Show`` is the quoted hex.
    """

    actual: bytes
    expected: bytes

    def haskell_show(self) -> str:
        return f'GenesisHashMismatch "{self.actual.hex()}" "{self.expected.hex()}"'

    def __str__(self) -> str:
        return (
            f'Wrong genesis file: the actual hash is "{self.actual.hex()}", but the expected '
            f'genesis hash given in the node configuration file is "{self.expected.hex()}"'
        )


@dataclass(eq=False)
class GenesisDecodeError(GenesisReadError):
    """Shelley.hs:318: aeson's ``eitherDecodeStrict'`` message (Shelley.hs:331-333)."""

    path: str
    message: str

    def haskell_show(self) -> str:
        from vibe.cardano.ledger.core._aeson import show_text

        return f"GenesisDecodeError {show_text(self.path)} {show_text(self.message)}"

    def __str__(self) -> str:
        from vibe.cardano.ledger.core._aeson import show_text

        return (
            f"There was an error parsing the genesis file: {show_text(self.path)} "
            f"Error: {show_text(self.message)}"
        )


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

    ``getFileSize`` first (a missing file fails there), then the read, then
    the blake2b-256 check, then the decode, so a tampered file is a
    :class:`GenesisHashMismatch` even when it no longer decodes. ``decode``
    raising ``ValueError`` becomes :class:`GenesisDecodeError` with its text
    (aeson's ``eitherDecodeStrict'`` failure: the typed decoders render it with
    ``vibe.cardano.ledger.core._aeson.decode_strict``).

    Haskell: ``readGenesisAny`` (Shelley.hs:118-138); ``readGenesis`` is the
    Shelley instance (:102-106). The mmap branch for files of 10 MB or more
    (:125-133) is a memory strategy with the same bytes, so it is not mirrored.
    """
    import os

    try:
        os.stat(path)
    except OSError as exc:
        raise GenesisReadFileError(
            path, show_io_error(path, "getFileSize:getFileStatus", exc)
        ) from exc
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as exc:
        raise GenesisReadFileError(path, show_io_error(path, "withBinaryFile", exc)) from exc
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
