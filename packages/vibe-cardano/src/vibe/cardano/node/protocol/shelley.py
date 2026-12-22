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
  are M7.3.7's (plan §2.3 #10), filled in place here.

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


@dataclass(eq=False)
class EnvelopeParseError(PraosLeaderCredentialsError):
    """The bulk credentials file is not a list of envelope triples (Shelley.hs:345)."""

    path: str
    message: str


@dataclass(eq=False)
class FileError(PraosLeaderCredentialsError):
    """A text envelope could not be read or decoded (Shelley.hs:346)."""

    path: str
    message: str


class OCertNotSpecified(PraosLeaderCredentialsError):
    """``--shelley-operational-certificate`` missing while other credentials
    are given (Shelley.hs:349, message at :372).
    """


class VRFKeyNotSpecified(PraosLeaderCredentialsError):
    """``--shelley-vrf-key`` missing (Shelley.hs:350, message at :373)."""


class KESKeyNotSpecified(PraosLeaderCredentialsError):
    """``--shelley-kes-key`` missing (Shelley.hs:351, message at :374)."""


@dataclass(eq=False)
class MismatchedKesKey(PraosLeaderCredentialsError):
    """The KES key is not the one the opcert certifies (Shelley.hs:352-356)."""

    kes_file: str
    cert_file: str


class GenesisReadError(_Error):
    """Haskell: ``GenesisReadError`` (Shelley.hs:315-319)."""


@dataclass(eq=False)
class GenesisReadFileError(GenesisReadError):
    """Shelley.hs:316."""

    path: str
    error: OSError


@dataclass(eq=False)
class GenesisHashMismatch(GenesisReadError):
    """The file's blake2b-256 differs from the ``*GenesisHash`` in
    ``config.json``: actual, then expected (Shelley.hs:317).
    """

    actual: bytes
    expected: bytes


@dataclass(eq=False)
class GenesisDecodeError(GenesisReadError):
    """Shelley.hs:318."""

    path: str
    message: str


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
    raise NotImplementedError("M7.2.9 implements read_leader_credentials")


def check_expected_genesis_hash(genesis_bytes: bytes, expected: bytes | None) -> bytes:
    """blake2b-256 of the file bytes; raise :class:`GenesisHashMismatch` if it
    differs from ``expected``.

    Haskell: ``checkExpectedGenesisHash`` (Shelley.hs:140-149).
    """
    raise NotImplementedError("M7.3.7 implements check_expected_genesis_hash")


def read_genesis_any[G](
    path: str, expected: bytes | None, decode: Callable[[bytes], G]
) -> tuple[G, bytes]:
    """Read a genesis file, check its hash, decode it; return it and its hash.

    Haskell: ``readGenesisAny`` (Shelley.hs:118-138); ``readGenesis`` is the
    Shelley instance (:102-106).
    """
    raise NotImplementedError("M7.3.7 implements read_genesis_any")


def genesis_hash_to_praos_nonce(genesis_hash: bytes) -> Nonce:
    """The initial Praos nonce: the Shelley genesis hash as a ``Nonce``.

    Haskell: ``genesisHashToPraosNonce`` (Shelley.hs:99-100).
    """
    raise NotImplementedError("M7.3.7 implements genesis_hash_to_praos_nonce")
