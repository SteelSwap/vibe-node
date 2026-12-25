"""``ConfigSupportsNode``: the system start and network magic a block config carries.

Haskell, at the cardano-node 11.2.4 pins (ouroboros-consensus 88ae3dbc):

* ``Ouroboros.Consensus.Config.SupportsNode.ConfigSupportsNode``
  (``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Config/SupportsNode.hs:9-11``):
  ``getSystemStart``, ``getNetworkMagic``;
* the hard fork instance (``.../HardFork/Combinator/Node.hs:35-56``):
  ``getSameConfigValue``, which takes each era's value and returns the first
  through ``getSameValue`` (``.../HardFork/Combinator/AcrossEras.hs:541-556``).
  Its "differing values across hard fork" check is an ``assertWithMsg``
  (``.../Util/Assert.hs:9-15``), compiled only with ``ENABLE_ASSERTIONS``,
  which the release build leaves off (``flag asserts``, ``default: False``,
  ``ouroboros-consensus.cabal:34-37, 63-65``). So the Cardano block's system
  start is **Byron's**, whatever the Shelley genesis says;
* the Shelley instance (``ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs:93-95``)
  and ``BlockConfig (ShelleyBlock proto era) = ShelleyConfig``
  (``.../Shelley/Ledger/Config.hs:46-90``, ``mkShelleyBlockConfig``);
* the Byron instance (``ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node.hs:292-299``):
  ``gdStartTime`` of the genesis data and the protocol magic id of
  ``BlockConfig ByronBlock = ByronConfig`` (``.../Byron/Ledger/Config.hs:40-66``).

The hard fork block config, ``HardForkBlockConfig (PerEraBlockConfig xs)``
(``.../HardFork/Combinator/Basics.hs:175-177``), is a tuple of per-era block
configs in era order, as ``TopLevelConfig.block`` holds it
(:func:`vibe.cardano.consensus.hardfork.combinator.basics.distrib_top_level_config`).

Byron's ``ByronConfig`` holds the whole Byron genesis ``Config``; vibe has no
Byron genesis type (the Byron ledger is DEFER-LOW, M7.4.27), so
:class:`ByronBlockConfig` keeps only the two projections ``ConfigSupportsNode``
reads (gap entry "the Byron block config holds two genesis fields").

Implementation module (plan module 8.12, part b).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from vibe.cardano.consensus.blockchain_time import SystemStart

__all__ = [
    "ByronBlockConfig",
    "ConfigSupportsNode",
    "ShelleyBlockConfig",
    "byron_block_config",
    "get_network_magic",
    "get_system_start",
    "mk_shelley_block_config",
]


@runtime_checkable
class ConfigSupportsNode(Protocol):
    """A block config that knows the system start and the network magic.

    Haskell: class ``ConfigSupportsNode blk`` (SupportsNode.hs:9-11), its
    methods taking the ``BlockConfig blk``.
    """

    def get_system_start(self) -> SystemStart:
        """``getSystemStart``."""
        ...

    def get_network_magic(self) -> int:
        """``getNetworkMagic`` (a ``Word32``)."""
        ...


@dataclass(frozen=True, slots=True)
class ShelleyBlockConfig:
    """``BlockConfig (ShelleyBlock proto era)``: what a Shelley-based era's blocks need.

    Haskell: ``ShelleyConfig { shelleyProtocolVersion, shelleySystemStart,
    shelleyNetworkMagic, shelleyBlockIssuerVKeys, shelleyVRFTiebreakerFlavor }``
    (Shelley/Ledger/Config.hs:46-62).
    """

    shelley_protocol_version: Any
    shelley_system_start: SystemStart
    shelley_network_magic: int
    shelley_block_issuer_vkeys: Mapping[bytes, bytes] = field(default_factory=dict)
    shelley_vrf_tiebreaker_flavor: Any = None

    def get_system_start(self) -> SystemStart:
        """``getSystemStart = shelleySystemStart`` (Shelley/Node/Common.hs:94)."""
        return self.shelley_system_start

    def get_network_magic(self) -> int:
        """``getNetworkMagic = shelleyNetworkMagic`` (Shelley/Node/Common.hs:95)."""
        return self.shelley_network_magic


def mk_shelley_block_config(
    prot_ver: Any,
    genesis: Any,
    block_issuer_vkeys: Mapping[bytes, bytes] | None = None,
    *,
    is_before_conway: bool,
) -> ShelleyBlockConfig:
    """``mkShelleyBlockConfig``: the system start and magic from the Shelley genesis.

    ``genesis`` is a ``ShelleyGenesis`` (``sg_system_start``,
    ``sg_network_magic``); ``block_issuer_vkeys`` is the map Haskell builds
    from the issuer keys (``hashKey k`` to ``k``), empty for a node that does
    not forge; ``is_before_conway`` is ``isBeforeConway (Proxy @era)``.

    Haskell: ``mkShelleyBlockConfig`` (Shelley/Ledger/Config.hs:67-90).
    """
    from vibe.cardano.consensus.shelley.block import shelley_vrf_tiebreaker_flavor

    return ShelleyBlockConfig(
        shelley_protocol_version=prot_ver,
        shelley_system_start=SystemStart(genesis.sg_system_start),
        shelley_network_magic=genesis.sg_network_magic,
        shelley_block_issuer_vkeys=dict(block_issuer_vkeys or {}),
        shelley_vrf_tiebreaker_flavor=shelley_vrf_tiebreaker_flavor(is_before_conway),
    )


@dataclass(frozen=True, slots=True)
class ByronBlockConfig:
    """The part of ``BlockConfig ByronBlock`` that ``ConfigSupportsNode`` reads.

    ``byron_start_time`` is ``gdStartTime (configGenesisData
    byronGenesisConfig)``, the Byron genesis ``startTime``;
    ``byron_protocol_magic_id`` is ``getProtocolMagicId (byronProtocolMagic
    cfg)``, the genesis ``protocolConsts.protocolMagic``. The rest of
    ``ByronConfig`` (the genesis ``Config``, ``byronProtocolVersion``,
    ``byronSoftwareVersion``) is the Byron ledger's (DEFER-LOW, M7.4.27).

    Haskell: ``ByronConfig`` (Byron/Ledger/Config.hs:40-54).
    """

    byron_start_time: SystemStart
    byron_protocol_magic_id: int

    def get_system_start(self) -> SystemStart:
        """``SystemStart . gdStartTime . extractGenesisData`` (Byron/Node.hs:292-295)."""
        return self.byron_start_time

    def get_network_magic(self) -> int:
        """``NetworkMagic . unProtocolMagicId . byronProtocolMagicId`` (Byron/Node.hs:297-299)."""
        return self.byron_protocol_magic_id


def byron_block_config(start_time: int, protocol_magic: int) -> ByronBlockConfig:
    """A :class:`ByronBlockConfig` from the Byron genesis ``startTime`` and ``protocolMagic``.

    ``startTime`` is whole POSIX seconds: ``GenesisData`` reads it with
    ``fromJSField obj "startTime"`` (cardano-ledger
    ``eras/byron/ledger/impl/src/Cardano/Chain/Genesis/Data.hs:95``), through
    canonical-json's ``UTCTime`` instance, a library not vendored at the pins.
    The devnet environments' Byron ``startTime`` and Shelley ``systemStart``
    name the same instant (``tests/conformance/vectors/ledger/devnet-conway/env``).
    """
    return ByronBlockConfig(SystemStart(datetime.fromtimestamp(start_time, UTC)), protocol_magic)


def _get_same_config_value(block_config: Any, get: str) -> Any:
    """``getSameConfigValue`` (HardFork/Combinator/Node.hs:43-56): the first era's value.

    ``getSameValue`` checks that every era agrees only when assertions are
    compiled in, and the release build does not: so the other eras are not
    read at all.
    """
    if not block_config:
        raise ValueError("getSameConfigValue: the hard fork block has no eras")
    return getattr(block_config[0], get)()


def get_system_start(block_config: Any) -> SystemStart:
    """``getSystemStart`` of a block config: an era's own, or the hard fork tuple's first.

    Haskell: ``getSystemStart`` (SupportsNode.hs:10); the hard fork instance
    ``getSystemStart = getSameConfigValue getSystemStart`` (Node.hs:35-37).
    """
    if isinstance(block_config, tuple):
        return _get_same_config_value(block_config, "get_system_start")
    return block_config.get_system_start()  # type: ignore[no-any-return]


def get_network_magic(block_config: Any) -> int:
    """``getNetworkMagic`` of a block config (the hard fork instance: Node.hs:38)."""
    if isinstance(block_config, tuple):
        return _get_same_config_value(block_config, "get_network_magic")
    return block_config.get_network_magic()  # type: ignore[no-any-return]
