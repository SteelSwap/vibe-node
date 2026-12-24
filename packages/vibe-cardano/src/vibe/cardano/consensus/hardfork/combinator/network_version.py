"""Node-to-client versions of the hard fork block.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.NetworkVersion``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/NetworkVersion.hs:40-120).
The ``BlockNodeToClientVersion`` of a ``HardForkBlock xs`` is a
:data:`HardForkNodeToClientVersion`: either the hard fork combinator is
disabled (only the first era, serialised as if there were no HFC) or it is
enabled with an HFC-specific version and one :data:`EraNodeToClientVersion`
per era (the ``NP``, here a tuple indexed by the ``CardanoEras`` position).

Only the node-to-client half is mirrored: the N2N versions are not used by
any vibe codec yet.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

__all__ = [
    "EraNodeToClientDisabled",
    "EraNodeToClientEnabled",
    "EraNodeToClientVersion",
    "HardForkNodeToClientDisabled",
    "HardForkNodeToClientEnabled",
    "HardForkNodeToClientVersion",
    "HardForkSpecificNodeToClientVersion",
    "is_hard_fork_node_to_client_enabled",
]


class HardForkSpecificNodeToClientVersion(enum.Enum):
    """Versioning of the HFC's own N2C additions (era tags, hard-fork queries).

    Haskell: ``data HardForkSpecificNodeToClientVersion =
    HardForkSpecificNodeToClientVersion3`` (NetworkVersion.hs:42-45): "Include
    the Genesis window in 'EraParams'".
    """

    HardForkSpecificNodeToClientVersion3 = 3


@dataclass(frozen=True, slots=True)
class EraNodeToClientEnabled:
    """Haskell: ``EraNodeToClientEnabled !(BlockNodeToClientVersion blk)`` (NetworkVersion.hs:80-81).

    ``version`` is the era block's own version (``ByronNodeToClientVersion`` or
    ``ShelleyNodeToClientVersion``).
    """

    version: object


@dataclass(frozen=True, slots=True)
class EraNodeToClientDisabled:
    """Haskell: ``EraNodeToClientDisabled`` (NetworkVersion.hs:82): the era is not
    serialisable at this version (HFC encoders throw ``HardForkEncoderDisabledEra``).
    """


type EraNodeToClientVersion = EraNodeToClientEnabled | EraNodeToClientDisabled
"""Haskell ``data EraNodeToClientVersion blk`` (NetworkVersion.hs:80-82)."""


@dataclass(frozen=True, slots=True)
class HardForkNodeToClientDisabled:
    """Haskell: ``HardForkNodeToClientDisabled :: BlockNodeToClientVersion x ->
    HardForkNodeToClientVersion (x ': xs)`` (NetworkVersion.hs:69-71).

    Only the first era (Byron for Cardano) is supported, with ``version`` its
    own block version, and is serialised without any HFC tag.
    """

    version: object


@dataclass(frozen=True, slots=True)
class HardForkNodeToClientEnabled:
    """Haskell: ``HardForkNodeToClientEnabled :: HardForkSpecificNodeToClientVersion ->
    NP EraNodeToClientVersion xs -> HardForkNodeToClientVersion xs``
    (NetworkVersion.hs:75-78).

    ``era_versions[i]`` is the version of the era at ``CardanoEras`` position ``i``.
    """

    hfc_version: HardForkSpecificNodeToClientVersion
    era_versions: tuple[EraNodeToClientVersion, ...]


type HardForkNodeToClientVersion = HardForkNodeToClientDisabled | HardForkNodeToClientEnabled
"""Haskell ``data HardForkNodeToClientVersion xs`` (NetworkVersion.hs:65-78), the
``BlockNodeToClientVersion (HardForkBlock xs)`` (NetworkVersion.hs:112)."""


def is_hard_fork_node_to_client_enabled(version: HardForkNodeToClientVersion) -> bool:
    """Haskell: ``isHardForkNodeToClientEnabled`` (NetworkVersion.hs:118-120)."""
    return isinstance(version, HardForkNodeToClientEnabled)
