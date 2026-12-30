"""The Genesis configuration as cardano-node 11.2.4 builds it (M7.3.19a).

Hand-traced from the Haskell at the pins (not Haskell answers; the frozen
answers are M7.0.16's T9 vectors, consumed by
``tests/conformance/genesis/test_genesis_config_vectors.py``):

* ``NG`` = ouroboros-consensus ``Ouroboros/Consensus/Node/Genesis.hs``
  (``mkGenesisConfig``, NG:108-190; ``defaultGenesisConfigFlags``, NG:88-99);
* ``ORPH`` = cardano-node ``Cardano/Node/Orphans.hs:49-59`` (``FromJSON
  GenesisConfigFlags``);
* ``POM`` = cardano-node ``Configuration/POM.hs`` (``LowLevelGenesisOptions``
  parsed at :409-410, used only in GenesisMode at :957-963);
* ``ADP`` = cardano-node ``Configuration/CardanoConfigAdapter.hs:183-186, 282-295``.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.network.blockfetch_logic import GenesisBlockFetchConfiguration
from vibe.cardano.node import pom
from vibe.cardano.node.__main__ import UnsupportedConfiguration, check_supported
from vibe.cardano.node.cardano_config import NodeConfigurationError
from vibe.cardano.node.configuration import ConsensusMode, make_node_configuration
from vibe.cardano.node.genesis_config import (
    DEFAULT_GENESIS_CONFIG_FLAGS,
    DISABLE_GENESIS_CONFIG,
    ENABLE_GENESIS_CONFIG_DEFAULT,
    ChainSyncLoPBucketDisabled,
    ChainSyncLoPBucketEnabled,
    ChainSyncLoPBucketEnabledConfig,
    CSJDisabled,
    CSJEnabled,
    CSJEnabledConfig,
    GenesisConfig,
    HistoricityCutoff,
    LoEAndGDDDisabled,
    LoEAndGDDEnabled,
    LoEAndGDDParams,
    mk_genesis_config,
)

ROOT = Path(__file__).resolve().parents[4]
COMPARE = ROOT / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config"
PS = 10**12  # picoseconds per second

ENABLED = GenesisConfig(
    block_fetch_config=GenesisBlockFetchConfiguration(grace_period=10 * PS),
    chain_sync_lop_bucket_config=ChainSyncLoPBucketEnabled(
        ChainSyncLoPBucketEnabledConfig(capacity=100_000, rate=Fraction(500))
    ),
    csj_config=CSJEnabled(CSJEnabledConfig(jump_size=4320)),
    loe_and_gdd_config=LoEAndGDDEnabled(LoEAndGDDParams(gdd_rate_limit=1 * PS)),
    historicity_cutoff=HistoricityCutoff(133_200 * PS),
)
"""``mkGenesisConfig (Just defaultGenesisConfigFlags)``, traced from NG:121-190."""


# ---------------------------------------------------------------------------
# mkGenesisConfig (NG:108-190)
# ---------------------------------------------------------------------------


def test_nothing_disables_every_component() -> None:
    """NG:109-120: grace 0, LoP/CSJ/LoE+GDD disabled, no historicity cutoff."""
    assert mk_genesis_config(None) == GenesisConfig(
        block_fetch_config=GenesisBlockFetchConfiguration(grace_period=0),
        chain_sync_lop_bucket_config=ChainSyncLoPBucketDisabled(),
        csj_config=CSJDisabled(),
        loe_and_gdd_config=LoEAndGDDDisabled(),
        historicity_cutoff=None,
    )
    assert mk_genesis_config(None) == DISABLE_GENESIS_CONFIG


def test_default_flags() -> None:
    """NG:88-99: the three components on, every option unset."""
    f = DEFAULT_GENESIS_CONFIG_FLAGS
    assert (f.enable_csj, f.enable_loe_and_gdd, f.enable_lop) == (True, True, True)
    assert (
        f.block_fetch_grace_period,
        f.bucket_capacity,
        f.bucket_rate,
        f.csj_jump_size,
        f.gdd_rate_limit,
    ) == (None,) * 5


def test_default_flags_give_the_documented_defaults() -> None:
    """NG:165-190: grace 10 s, capacity 100 000, rate 500/s, jump 2*2160, GDD 1 s;
    NG:148-151: cutoff 3*2160*20 + 3600 = 133 200 s. ``enableGenesisConfigDefault``
    (NG:101-102) is the same value.
    """
    assert mk_genesis_config(DEFAULT_GENESIS_CONFIG_FLAGS) == ENABLED
    assert ENABLE_GENESIS_CONFIG_DEFAULT == ENABLED
    assert ENABLED.historicity_cutoff == HistoricityCutoff((3 * 2160 * 20 + 3600) * PS)


@pytest.mark.parametrize(
    ("flag", "field", "disabled"),
    [
        ("enable_lop", "chain_sync_lop_bucket_config", ChainSyncLoPBucketDisabled()),
        ("enable_csj", "csj_config", CSJDisabled()),
        ("enable_loe_and_gdd", "loe_and_gdd_config", LoEAndGDDDisabled()),
    ],
)
def test_each_flag_disables_only_its_component(flag: str, field: str, disabled: object) -> None:
    """NG:127-147: each ``if gcfEnable*`` picks one field; the grace period and the
    historicity cutoff do not depend on any flag (NG:123-126, :151).
    """
    cfg = mk_genesis_config(dataclasses.replace(DEFAULT_GENESIS_CONFIG_FLAGS, **{flag: False}))
    assert cfg == dataclasses.replace(ENABLED, **{field: disabled})


def test_all_flags_off_still_sets_the_cutoff_and_grace() -> None:
    """GenesisMode with every component off is not Praos: the historicity cutoff is
    ``Just`` and the grace period 10 s (NG:121-152), unlike ``mkGenesisConfig Nothing``.
    """
    flags = dataclasses.replace(
        DEFAULT_GENESIS_CONFIG_FLAGS, enable_csj=False, enable_loe_and_gdd=False, enable_lop=False
    )
    cfg = mk_genesis_config(flags)
    assert cfg.historicity_cutoff == HistoricityCutoff(133_200 * PS)
    assert cfg.block_fetch_config == GenesisBlockFetchConfiguration(10 * PS)
    assert cfg != DISABLE_GENESIS_CONFIG


def test_options_override_the_defaults() -> None:
    """NG:186-190: ``fromMaybe default``; the rate is ``fromInteger @Rational`` (NG:188)."""
    flags = dataclasses.replace(
        DEFAULT_GENESIS_CONFIG_FLAGS,
        block_fetch_grace_period=3 * PS,
        bucket_capacity=-7,
        bucket_rate=3,
        csj_jump_size=200,
        gdd_rate_limit=0,
    )
    assert mk_genesis_config(flags) == GenesisConfig(
        block_fetch_config=GenesisBlockFetchConfiguration(3 * PS),
        chain_sync_lop_bucket_config=ChainSyncLoPBucketEnabled(
            ChainSyncLoPBucketEnabledConfig(capacity=-7, rate=Fraction(3))
        ),
        csj_config=CSJEnabled(CSJEnabledConfig(200)),
        loe_and_gdd_config=LoEAndGDDEnabled(LoEAndGDDParams(0)),
        historicity_cutoff=HistoricityCutoff(133_200 * PS),
    )


def test_options_of_a_disabled_component_are_dropped() -> None:
    """NG:127-147: a disabled component carries no parameters at all."""
    flags = dataclasses.replace(
        DEFAULT_GENESIS_CONFIG_FLAGS, enable_lop=False, bucket_capacity=1, bucket_rate=1
    )
    assert mk_genesis_config(flags).chain_sync_lop_bucket_config == ChainSyncLoPBucketDisabled()


# ---------------------------------------------------------------------------
# FromJSON GenesisConfigFlags (ORPH:49-59)
# ---------------------------------------------------------------------------


def test_empty_object_is_the_default_flags() -> None:
    assert pom.genesis_config_flags("L", {}) == DEFAULT_GENESIS_CONFIG_FLAGS


def test_null_enable_flags_are_true() -> None:
    """``.:? ... .!= True``: ``null`` is ``Nothing`` (ORPH:52-54)."""
    flags = pom.genesis_config_flags(
        "L", {"EnableCSJ": None, "EnableLoEAndGDD": None, "EnableLoP": None}
    )
    assert flags == DEFAULT_GENESIS_CONFIG_FLAGS


def test_every_key() -> None:
    flags = pom.genesis_config_flags(
        "L",
        {
            "EnableCSJ": False,
            "EnableLoEAndGDD": False,
            "EnableLoP": False,
            "BlockFetchGracePeriod": 2,
            "BucketCapacity": 5,
            "BucketRate": -2,
            "CSJJumpSize": 4321,
            "GDDRateLimit": 0.25,
            "SomethingElse": "ignored",
        },
    )
    assert flags == pom.GenesisConfigFlags(
        enable_csj=False,
        enable_loe_and_gdd=False,
        enable_lop=False,
        block_fetch_grace_period=2 * PS,
        bucket_capacity=5,
        bucket_rate=-2,
        csj_jump_size=4321,
        gdd_rate_limit=PS // 4,
    )


@pytest.mark.parametrize(
    ("seconds", "picoseconds"),
    [
        (0, 0),
        (1.5, 1_500_000_000_000),
        (0.1, 100_000_000_000),
        (1e-12, 1),
        (1.5e-12, 1),  # Pico's fromRational floors
        (-1.5e-12, -2),
    ],
)
def test_diff_time_seconds_floor_to_picoseconds(seconds: float, picoseconds: int) -> None:
    """``DiffTime``'s ``realToFrac`` into ``Pico`` (``floor``), from the decimal written."""
    flags = pom.genesis_config_flags("L", {"GDDRateLimit": seconds})
    assert flags.gdd_rate_limit == picoseconds


@pytest.mark.parametrize(
    "bad",
    [
        {"EnableCSJ": "yes"},
        {"EnableLoP": 1},
        {"BucketCapacity": 1.5},
        {"BucketRate": "500"},
        {"CSJJumpSize": -1},
        {"CSJJumpSize": 2**64},
        {"GDDRateLimit": "1s"},
        {"BlockFetchGracePeriod": True},
        # Python's json reads Infinity/NaN and YAML .inf/.nan as floats; aeson's
        # Scientific has neither, so the parse fails (not a bare ValueError).
        {"GDDRateLimit": float("inf")},
        {"BlockFetchGracePeriod": float("nan")},
    ],
)
def test_type_errors_fail_the_parse(bad: dict) -> None:
    with pytest.raises(pom.ConfigParseError):
        pom.genesis_config_flags("LowLevelGenesisOptions", bad)


def test_integral_numbers_written_as_floats() -> None:
    """Aeson reads an integral ``Scientific`` as an ``Integer``/``Word64``."""
    flags = pom.genesis_config_flags("L", {"BucketCapacity": 2.0, "CSJJumpSize": 1e3})
    assert (flags.bucket_capacity, flags.csj_jump_size) == (2, 1000)


def test_not_an_object() -> None:
    """``withObject "GenesisConfigFlags"`` (ORPH:50)."""
    with pytest.raises(pom.ConfigParseError, match="expected Object"):
        pom.genesis_config_flags("LowLevelGenesisOptions", [])


# ---------------------------------------------------------------------------
# makeNodeConfiguration (POM:957-963) and the envelope (ADP:183-186)
# ---------------------------------------------------------------------------


@pytest.fixture
def legacy_dir(tmp_path: Path) -> Path:
    for f in COMPARE.iterdir():
        shutil.copy(f, tmp_path / f.name)
    return tmp_path


def _legacy(d: Path, **changes: object) -> list[str]:
    cfg = json.loads((d / "config.json").read_text())
    cfg.update(changes)
    path = d / "edited.json"
    path.write_text(json.dumps(cfg))
    return ["run", "--config", str(path)]


def test_legacy_praos_mode_is_disabled_genesis(legacy_dir: Path) -> None:
    """PraosMode: ``mkGenesisConfig Nothing`` whatever the options say (POM:957-963)."""
    nc = make_node_configuration(
        _legacy(legacy_dir, ConsensusMode="PraosMode", LowLevelGenesisOptions={"BucketRate": 9})
    )
    assert nc.consensus_mode is ConsensusMode.PRAOS_MODE
    assert nc.genesis_config == DISABLE_GENESIS_CONFIG


def test_legacy_praos_mode_still_parses_the_options(legacy_dir: Path) -> None:
    """``LowLevelGenesisOptions`` is decoded in every mode (POM:409-410), so a
    malformed object fails a PraosMode configuration too.
    """
    with pytest.raises(ValueError, match="EnableCSJ"):
        make_node_configuration(
            _legacy(
                legacy_dir, ConsensusMode="PraosMode", LowLevelGenesisOptions={"EnableCSJ": "no"}
            )
        )


def test_legacy_genesis_mode_without_options(legacy_dir: Path) -> None:
    """GenesisMode with no ``LowLevelGenesisOptions``: ``defaultGenesisConfigFlags``
    from the default partial configuration (POM:839), so every component is on.
    """
    nc = make_node_configuration(_legacy(legacy_dir, ConsensusMode="GenesisMode"))
    assert nc.genesis_config == ENABLED
    with pytest.raises(UnsupportedConfiguration, match="GenesisMode"):
        check_supported(nc)  # the refusal stays until M7.3.19e


def test_legacy_genesis_mode_with_options(legacy_dir: Path) -> None:
    nc = make_node_configuration(
        _legacy(
            legacy_dir,
            ConsensusMode="GenesisMode",
            LowLevelGenesisOptions={"EnableLoP": False, "CSJJumpSize": 100},
        )
    )
    assert nc.genesis_config == dataclasses.replace(
        ENABLED,
        chain_sync_lop_bucket_config=ChainSyncLoPBucketDisabled(),
        csj_config=CSJEnabled(CSJEnabledConfig(100)),
    )


def _envelope(d: Path, consensus: dict) -> list[str]:
    cfg = json.loads((d / "config-envelope.json").read_text())
    cfg["Configuration"]["Consensus"] = consensus
    path = d / "edited-envelope.json"
    path.write_text(json.dumps(cfg))
    return ["run", "--config", str(path)]


def test_envelope_genesis_mode(legacy_dir: Path) -> None:
    """ADP:183-186 maps ``Cfg.GenesisMode flags`` through ``fromCfgGenesisFlags``;
    the object's decoding is assumed to be ORPH's (Q7 on the design page).
    """
    nc = make_node_configuration(_envelope(legacy_dir, {"ConsensusMode": "GenesisMode"}))
    assert nc.genesis_config == ENABLED
    nc = make_node_configuration(
        _envelope(
            legacy_dir,
            {"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": {"GDDRateLimit": 2}},
        )
    )
    assert nc.genesis_config == dataclasses.replace(
        ENABLED, loe_and_gdd_config=LoEAndGDDEnabled(LoEAndGDDParams(2 * PS))
    )


def test_envelope_malformed_options(legacy_dir: Path) -> None:
    with pytest.raises(NodeConfigurationError, match="Consensus: LowLevelGenesisOptions"):
        make_node_configuration(
            _envelope(
                legacy_dir,
                {"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": {"EnableLoP": 0}},
            )
        )


def test_envelope_praos_mode(legacy_dir: Path) -> None:
    nc = make_node_configuration(_envelope(legacy_dir, {"ConsensusMode": "PraosMode"}))
    assert nc.genesis_config == DISABLE_GENESIS_CONFIG


def test_official_mainnet_configuration_runs_every_component() -> None:
    """The 11.2.4 mainnet file is an envelope with GenesisMode and no low-level
    options (``configuration/cardano/mainnet-config.json:4-6``), so every component
    is on with its default (assuming ORPH's decoding, Q7).
    """
    cfg = ROOT / "vendor/cardano-node/configuration/cardano/mainnet-config.json"
    nc = make_node_configuration(["run", "--config", str(cfg)])
    assert nc.consensus_mode is ConsensusMode.GENESIS_MODE
    assert nc.genesis_config == ENABLED
