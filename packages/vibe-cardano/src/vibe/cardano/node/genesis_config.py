"""The Genesis configuration: ``GenesisConfigFlags`` and ``mkGenesisConfig`` (M7.3.19a).

Haskell, ouroboros-consensus 88ae3dbc (the 11.2.4 pin):

* ``NG`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
  ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Genesis.hs
* ``CSC`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs
* ``HC`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/MiniProtocol/ChainSync/Client/HistoricityCheck.hs

=====================================  ==========================================
Haskell                                vibe
=====================================  ==========================================
``GenesisConfigFlags``                 :class:`GenesisConfigFlags` (NG:76-86)
``defaultGenesisConfigFlags``          :data:`DEFAULT_GENESIS_CONFIG_FLAGS` (NG:88-99)
``mkGenesisConfig``                    :func:`mk_genesis_config` (NG:108-190)
``enableGenesisConfigDefault``         :data:`ENABLE_GENESIS_CONFIG_DEFAULT` (NG:101-102)
``disableGenesisConfig``               :data:`DISABLE_GENESIS_CONFIG` (NG:104-106)
``GenesisConfig``                      :class:`GenesisConfig` (NG:66-73)
``LoEAndGDDConfig``                    :class:`LoEAndGDDEnabled` | :class:`LoEAndGDDDisabled`
                                       (NG:57-60)
``LoEAndGDDParams``                    :class:`LoEAndGDDParams` (NG:192-198)
``ChainSyncLoPBucketConfig``           :class:`ChainSyncLoPBucketEnabled` |
                                       :class:`ChainSyncLoPBucketDisabled` (CSC:196-203)
``ChainSyncLoPBucketEnabledConfig``    :class:`ChainSyncLoPBucketEnabledConfig` (CSC:187-194)
``CSJConfig``                          :class:`CSJEnabled` | :class:`CSJDisabled` (CSC:205-212)
``CSJEnabledConfig``                   :class:`CSJEnabledConfig` (CSC:214-233)
``HistoricityCutoff``                  :class:`HistoricityCutoff` (HC:117-120)
=====================================  ==========================================

The chain-sync, historicity and block-fetch configuration types live in other
Haskell modules (``CSC``, ``HC``, ``Ouroboros.Network.BlockFetch``); they are
defined here because ``mkGenesisConfig`` is their only producer at the pin, and
the modules that consume them (M7.7.14 LoP, M7.7.15 CSJ, M7.7.16 Genesis block
fetch) import them from here. ``GenesisBlockFetchConfiguration`` already exists
in :mod:`vibe.cardano.network.blockfetch_logic` and is reused.

**Times.** Haskell's ``DiffTime`` and ``NominalDiffTime`` have picosecond
resolution; here they are ``int`` picoseconds, as in the block-fetch modules.

**The parse** (``instance FromJSON GenesisConfigFlags``, cardano-node
``Cardano/Node/Orphans.hs:49-59``) is :func:`vibe.cardano.node.pom.genesis_config_flags`.

**Quirks kept, not fixed** (design page ``docs/development/genesis-mode.md`` §2.1):

* ``gcBlockFetchConfig`` is built here, but nothing at the pin reads it outside
  this function and the test suites: the node installs
  ``defaultBlockFetchConfiguration`` (consensus ``Node.hs:981``), whose Genesis
  grace period is a constant 10 s, in both modes. So ``BlockFetchGracePeriod``
  reaches :attr:`GenesisConfig.block_fetch_config` and changes nothing else.
* The CSJ jump size defaults to ``2 * 2160`` slots on every network and in every
  era (NG:177-182), and the historicity cutoff is mainnet's 133 200 s on every
  network and is not configurable (NG:148-151).

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterparts named above.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.network.blockfetch_logic import GenesisBlockFetchConfiguration
from vibe.cardano.network.peer_gsv import PICO

__all__ = [
    "DEFAULT_GENESIS_CONFIG_FLAGS",
    "DISABLE_GENESIS_CONFIG",
    "ENABLE_GENESIS_CONFIG_DEFAULT",
    "CSJConfig",
    "CSJDisabled",
    "CSJEnabled",
    "CSJEnabledConfig",
    "ChainSyncLoPBucketConfig",
    "ChainSyncLoPBucketDisabled",
    "ChainSyncLoPBucketEnabled",
    "ChainSyncLoPBucketEnabledConfig",
    "GenesisConfig",
    "GenesisConfigFlags",
    "HistoricityCutoff",
    "LoEAndGDDConfig",
    "LoEAndGDDDisabled",
    "LoEAndGDDEnabled",
    "LoEAndGDDParams",
    "mk_genesis_config",
]


# ---------------------------------------------------------------------------
# The component configurations (CSC, HC, NG)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainSyncLoPBucketEnabledConfig:
    """``ChainSyncLoPBucketEnabledConfig`` (CSC:187-194).

    Attributes:
        capacity: ``csbcCapacity :: Integer``, the bucket's capacity in tokens.
        rate: ``csbcRate :: Rational``, tokens leaked per second.
    """

    capacity: int
    rate: Fraction


@dataclass(frozen=True, slots=True)
class ChainSyncLoPBucketDisabled:
    """``ChainSyncLoPBucketDisabled`` (CSC:197-200): no bucket, and its thread never starts."""


@dataclass(frozen=True, slots=True)
class ChainSyncLoPBucketEnabled:
    """``ChainSyncLoPBucketEnabled ChainSyncLoPBucketEnabledConfig`` (CSC:201-202)."""

    config: ChainSyncLoPBucketEnabledConfig


type ChainSyncLoPBucketConfig = ChainSyncLoPBucketDisabled | ChainSyncLoPBucketEnabled
"""``ChainSyncLoPBucketConfig`` (CSC:196-203)."""


@dataclass(frozen=True, slots=True)
class CSJEnabledConfig:
    """``CSJEnabledConfig`` (CSC:214-233).

    Attributes:
        jump_size: ``csjcJumpSize :: SlotNo``, the ideal number of slots between
            two jumps (best effort).
    """

    jump_size: int


@dataclass(frozen=True, slots=True)
class CSJDisabled:
    """``CSJDisabled`` (CSC:207-209): every client syncs the whole chain of its peer."""


@dataclass(frozen=True, slots=True)
class CSJEnabled:
    """``CSJEnabled CSJEnabledConfig`` (CSC:210-211)."""

    config: CSJEnabledConfig


type CSJConfig = CSJDisabled | CSJEnabled
"""``CSJConfig`` (CSC:205-212)."""


@dataclass(frozen=True, slots=True)
class HistoricityCutoff:
    """``newtype HistoricityCutoff = HistoricityCutoff { getHistoricityCutoff ::
    NominalDiffTime }`` (HC:117-120).

    Attributes:
        cutoff: ``getHistoricityCutoff``, in picoseconds.
    """

    cutoff: int


@dataclass(frozen=True, slots=True)
class LoEAndGDDParams:
    """``newtype LoEAndGDDParams`` (NG:192-198).

    Attributes:
        gdd_rate_limit: ``lgpGDDRateLimit :: DiffTime`` in picoseconds: evaluate
            the GDD no faster than once per this period; 0 means as soon as possible.
    """

    gdd_rate_limit: int


@dataclass(frozen=True, slots=True)
class LoEAndGDDDisabled:
    """``LoEAndGDDDisabled`` (NG:59)."""


@dataclass(frozen=True, slots=True)
class LoEAndGDDEnabled[A]:
    """``LoEAndGDDEnabled !a`` (NG:58)."""

    value: A


type LoEAndGDDConfig[A] = LoEAndGDDDisabled | LoEAndGDDEnabled[A]
"""``data LoEAndGDDConfig a`` (NG:55-60): whether the Limit on Eagerness and the
Genesis Density Disconnector run.
"""


# ---------------------------------------------------------------------------
# GenesisConfigFlags and GenesisConfig (NG)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GenesisConfigFlags:
    """``GenesisConfigFlags``, the flags and low-level options as parsed (NG:75-86).

    Attributes:
        enable_csj: ``gcfEnableCSJ``.
        enable_loe_and_gdd: ``gcfEnableLoEAndGDD``.
        enable_lop: ``gcfEnableLoP``.
        block_fetch_grace_period: ``gcfBlockFetchGracePeriod :: Maybe DiffTime``,
            picoseconds.
        bucket_capacity: ``gcfBucketCapacity :: Maybe Integer``.
        bucket_rate: ``gcfBucketRate :: Maybe Integer``.
        csj_jump_size: ``gcfCSJJumpSize :: Maybe SlotNo``.
        gdd_rate_limit: ``gcfGDDRateLimit :: Maybe DiffTime``, picoseconds.
    """

    enable_csj: bool
    enable_loe_and_gdd: bool
    enable_lop: bool
    block_fetch_grace_period: int | None
    bucket_capacity: int | None
    bucket_rate: int | None
    csj_jump_size: int | None
    gdd_rate_limit: int | None


DEFAULT_GENESIS_CONFIG_FLAGS = GenesisConfigFlags(
    enable_csj=True,
    enable_loe_and_gdd=True,
    enable_lop=True,
    block_fetch_grace_period=None,
    bucket_capacity=None,
    bucket_rate=None,
    csj_jump_size=None,
    gdd_rate_limit=None,
)
"""``defaultGenesisConfigFlags`` (NG:88-99): every component on, every option unset."""


@dataclass(frozen=True, slots=True)
class GenesisConfig:
    """``GenesisConfig``, the configuration of every Genesis component (NG:62-73).

    Attributes:
        block_fetch_config: ``gcBlockFetchConfig`` (read by nothing in the node
            at the pin; see the module docstring).
        chain_sync_lop_bucket_config: ``gcChainSyncLoPBucketConfig``.
        csj_config: ``gcCSJConfig``.
        loe_and_gdd_config: ``gcLoEAndGDDConfig :: LoEAndGDDConfig LoEAndGDDParams``.
        historicity_cutoff: ``gcHistoricityCutoff :: Maybe HistoricityCutoff``;
            ``None`` is no historicity check.
    """

    block_fetch_config: GenesisBlockFetchConfiguration
    chain_sync_lop_bucket_config: ChainSyncLoPBucketConfig
    csj_config: CSJConfig
    loe_and_gdd_config: LoEAndGDDConfig[LoEAndGDDParams]
    historicity_cutoff: HistoricityCutoff | None


# The defaults of mkGenesisConfig's where clause (NG:165-185).
_DEFAULT_BLOCK_FETCH_GRACE_PERIOD = 10 * PICO
"""``defaultBlockFetchGracePeriod = 10`` seconds (NG:165-168)."""
_DEFAULT_CAPACITY = 100_000
"""``defaultCapacity = 100_000`` tokens (NG:170-174)."""
_DEFAULT_RATE = Fraction(500)
"""``defaultRate = 500`` tokens per second, one per 2 ms (NG:175)."""
_DEFAULT_CSJ_JUMP_SIZE = 2 * 2160
"""``defaultCSJJumpSize = 2 * 2160``, Byron's forecast range, on every network (NG:177-182)."""
_DEFAULT_GDD_RATE_LIMIT = 1 * PICO
"""``defaultGDDRateLimit = 1.0`` seconds (NG:184-185)."""
_HISTORICITY_CUTOFF = HistoricityCutoff((3 * 2160 * 20 + 3600) * PICO)
"""``HistoricityCutoff $ 3 * 2160 * 20 + 3600``: one mainnet Shelley stability window
(3k/f slots of one second) plus an hour, 133 200 s, on every network (NG:148-151).
"""


def mk_genesis_config(flags: GenesisConfigFlags | None) -> GenesisConfig:
    """Build the Genesis configuration; ``None`` disables every component (Praos behaviour).

    cardano-node calls it with ``None`` in ``PraosMode`` and with the parsed
    flags in ``GenesisMode`` (``makeNodeConfiguration``, cardano-node
    ``Configuration/POM.hs:957-963``).

    Haskell: ``mkGenesisConfig`` (NG:108-190). ``Nothing`` (NG:109-120): grace
    period 0, LoP, CSJ and LoE/GDD disabled, no historicity cutoff. ``Just cfg``
    (NG:121-190): each component follows its enable flag, each unset option
    takes the ``where`` clause's default, the bucket rate is ``fromInteger @Rational``
    (NG:188), and the historicity cutoff is always set.
    """
    if flags is None:
        return GenesisConfig(
            block_fetch_config=GenesisBlockFetchConfiguration(grace_period=0),
            chain_sync_lop_bucket_config=ChainSyncLoPBucketDisabled(),
            csj_config=CSJDisabled(),
            loe_and_gdd_config=LoEAndGDDDisabled(),
            historicity_cutoff=None,
        )

    def or_default[T](value: T | None, default: T) -> T:
        """``fromMaybe default value`` (NG:186-190)."""
        return default if value is None else value

    lop: ChainSyncLoPBucketConfig = (
        ChainSyncLoPBucketEnabled(
            ChainSyncLoPBucketEnabledConfig(
                capacity=or_default(flags.bucket_capacity, _DEFAULT_CAPACITY),
                rate=(_DEFAULT_RATE if flags.bucket_rate is None else Fraction(flags.bucket_rate)),
            )
        )
        if flags.enable_lop
        else ChainSyncLoPBucketDisabled()
    )
    csj: CSJConfig = (
        CSJEnabled(CSJEnabledConfig(or_default(flags.csj_jump_size, _DEFAULT_CSJ_JUMP_SIZE)))
        if flags.enable_csj
        else CSJDisabled()
    )
    loe_and_gdd: LoEAndGDDConfig[LoEAndGDDParams] = (
        LoEAndGDDEnabled(
            LoEAndGDDParams(or_default(flags.gdd_rate_limit, _DEFAULT_GDD_RATE_LIMIT))
        )
        if flags.enable_loe_and_gdd
        else LoEAndGDDDisabled()
    )
    return GenesisConfig(
        block_fetch_config=GenesisBlockFetchConfiguration(
            grace_period=or_default(
                flags.block_fetch_grace_period, _DEFAULT_BLOCK_FETCH_GRACE_PERIOD
            )
        ),
        chain_sync_lop_bucket_config=lop,
        csj_config=csj,
        loe_and_gdd_config=loe_and_gdd,
        historicity_cutoff=_HISTORICITY_CUTOFF,
    )


ENABLE_GENESIS_CONFIG_DEFAULT = mk_genesis_config(DEFAULT_GENESIS_CONFIG_FLAGS)
"""``enableGenesisConfigDefault = mkGenesisConfig $ Just defaultGenesisConfigFlags`` (NG:101-102)."""

DISABLE_GENESIS_CONFIG = mk_genesis_config(None)
"""``disableGenesisConfig = mkGenesisConfig Nothing`` (NG:104-106): Praos behaviour."""
