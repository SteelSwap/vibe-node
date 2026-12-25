"""Haskell's genesis test examples, ported value for value (m7.4.18).

Each value is the one the cardano-ledger test suite compares its golden genesis
file with, so ``decode(file) == example`` here is Haskell's own check:

* :func:`example_shelley_genesis` is ``exampleShelleyGenesis``
  (vendor/cardano-ledger/eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Serialisation/Golden/Genesis.hs:192-285),
  checked against ``test/Golden/ShelleyGenesis`` by ``goldenTestJSON`` (:60-64).
  The values derived from seeds there (the pool id, VRF key hash, reward
  account and owner: ``mkKeyPair (RawSeed ...)``, ``Cast.aliceSHK``) are taken
  from the same file's ``expectedTokens`` (:79-175), the CBOR the example must
  serialise to, never from the JSON golden under test.
* :func:`expected_alonzo_genesis` is ``expectedGenesis`` with
  ``expectedPParams`` (vendor/cardano-ledger/eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:325-513),
  checked against ``golden/mainnet-alonzo-genesis.json`` (:222-228).
* :func:`expected_conway_genesis` is ``expectedConwayGenesis``
  (vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Genesis.hs:31-139),
  checked against ``eras/conway/impl/test/data/conway-genesis.json`` by
  ``goldenConwayGenesisJSON`` (Conway/GenesisSpec.hs:33-41).

Haskell compares ``ListMap``s as sorted lists (Data/ListMap.hs:63-64), so
:func:`list_map_eq` does too.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from fractions import Fraction
from ipaddress import IPv4Address, IPv6Address
from typing import Any

from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    DnsName,
    EpochInterval,
    Network,
    NonNegativeInterval,
    Port,
    PositiveUnitInterval,
    ProtVer,
    UnitInterval,
    Url,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.keys import GenDelegPair, KeyHash, ScriptHash, VRFVerKeyHash
from vibe.cardano.ledger.core.plutus.cost_models import cost_model_init_param_count, mk_cost_model
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, Prices
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.state.stake_pool import (
    MultiHostName,
    PoolMetadata,
    SingleHostAddr,
    SingleHostName,
    StakePoolParams,
)
from vibe.cardano.ledger.eras.alonzo.genesis import AlonzoGenesis
from vibe.cardano.ledger.eras.conway.genesis import ConwayGenesis, UpgradeConwayPParams
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor, Constitution
from vibe.cardano.ledger.eras.conway.governance.state import Committee
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley.genesis import (
    NominalDiffTimeMicro,
    ShelleyGenesis,
    ShelleyGenesisPParams,
    ShelleyGenesisStaking,
)


def _kh(h: str) -> KeyHash:
    return KeyHash(bytes.fromhex(h))


def _sh(h: str) -> ScriptHash:
    return ScriptHash(bytes.fromhex(h))


def _unit(r: Fraction) -> UnitInterval:
    v = UnitInterval.bound_rational(r)
    assert v is not None
    return v


def _nonneg(r: Fraction) -> NonNegativeInterval:
    v = NonNegativeInterval.bound_rational(r)
    assert v is not None
    return v


def list_map_eq(a: tuple[tuple[Any, Any], ...], b: tuple[tuple[Any, Any], ...]) -> bool:
    """``Eq (ListMap k v)``: ``L.sort xs == L.sort ys`` (Data/ListMap.hs:63-64).

    Python cannot order every key and value type, so the pairs are compared as
    multisets, which is the same relation.
    """
    rest = list(b)
    for kv in a:
        if kv not in rest:
            return False
        rest.remove(kv)
    return not rest


def genesis_eq(got: Any, want: Any) -> bool:
    """Field-wise equality with ``ListMap`` fields compared as Haskell does.

    A field declared ``compare=False`` takes no part, as in the type's own
    ``__eq__`` (``CostModel``'s evaluation context, which Haskell's ``Eq``
    instance ignores, CostModels.hs:187-188).
    """
    if dataclasses.is_dataclass(got) and type(got) is type(want):
        for f in dataclasses.fields(got):
            if not f.compare:
                continue
            x, y = getattr(got, f.name), getattr(want, f.name)
            if (
                isinstance(x, tuple)
                and isinstance(y, tuple)
                and all(isinstance(p, tuple) and len(p) == 2 for p in (*x, *y))
            ):
                if not list_map_eq(x, y):
                    return False
            elif not genesis_eq(x, y):
                return False
        return True
    return bool(got == want)


# ---------------------------------------------------------------------------
# exampleShelleyGenesis
# ---------------------------------------------------------------------------


def example_shelley_genesis() -> ShelleyGenesis:
    """``exampleShelleyGenesis`` (Shelley Serialisation/Golden/Genesis.hs:192-285)."""
    # emptyPParams @ShelleyEra & ppDL .~ 0.019 & ppMaxBBSizeL .~ 239857 & ppMaxBHSizeL .~ 17569;
    # the remaining values are emptyShelleyPParams' (the 17 tokens at Genesis.hs:96-131).
    zero = CompactCoin(0)
    pparams = ShelleyGenesisPParams(
        tx_fee_per_byte=CoinPerByte(zero),
        tx_fee_fixed=zero,
        max_bb_size=239857,
        max_tx_size=2048,
        max_bh_size=17569,
        key_deposit=zero,
        pool_deposit=zero,
        e_max=EpochInterval(0),
        n_opt=100,
        a0=_nonneg(Fraction(0)),
        rho=_unit(Fraction(0)),
        tau=_unit(Fraction(0)),
        d=_unit(Fraction(19, 1000)),
        extra_entropy=NEUTRAL_NONCE,
        protocol_version=ProtVer(2, 0),
        min_utxo_value=zero,
        min_pool_cost=zero,
    )
    # Seed-derived values, from expectedTokens (Genesis.hs:150-171).
    pool_id = _kh("4e130c0bdeb7768edf2e8f85007fd52073e3dc1871f4c47f9dfca92e")
    vrf = VRFVerKeyHash(
        bytes.fromhex("68f9cfd33ac8f044facc664db5aa1b73c0b0f5435b85e7b520bb2f1a92f02999")
    )
    alice_stake = _kh("4e88cc2d27c364aaf90648a87dfb95f8ee103ba67fa1f12f5e86c42a")
    params = StakePoolParams(
        spp_id=pool_id,
        spp_vrf=vrf,
        spp_bls_key=None,
        spp_pledge=Coin(1),
        spp_cost=Coin(5),
        spp_margin=_unit(Fraction(1, 4)),
        spp_account_address=AccountAddress(
            int(Network.TESTNET), AccountId(KeyHashObj(alice_stake))
        ),
        spp_owners=frozenset({alice_stake}),
        spp_relays=(
            SingleHostAddr(Port(1234), IPv4Address("0.0.0.0"), IPv6Address("2001:db8:a::123")),
            SingleHostName(None, DnsName("cool.domain.com")),
            MultiHostName(DnsName("cool.domain.com")),
        ),
        spp_metadata=PoolMetadata(Url("best.pool.com"), b"100ab{}100ab{}"),
    )
    # Addr Testnet (KeyHashObj e1bade...) (StakeRefBase (KeyHashObj f5ca93...)), serialised.
    addr = bytes.fromhex(
        "00e1bade2ab9465a24fd5eaa4b7388303917338f853a48b11a5fc9964a"
        "f5ca93fb6516ebde3d150b3e2acb1909532730de33832ffb229cb20d"
    )
    coeff = PositiveUnitInterval.bound_rational(Fraction(259, 1000))
    assert coeff is not None
    return ShelleyGenesis(
        sg_system_start=datetime.fromtimestamp(1234566789, tz=UTC),
        sg_network_magic=4036000900,
        sg_network_id=Network.TESTNET,
        sg_active_slots_coeff=coeff,
        sg_security_param=120842,
        sg_epoch_length=1215,
        sg_slots_per_kes_period=8541,
        sg_max_kes_evolutions=28899,
        sg_slot_length=NominalDiffTimeMicro(8_000_000),
        sg_update_quorum=16991,
        sg_max_lovelace_supply=71,
        sg_protocol_params=pparams,
        sg_gen_delegs={
            _kh("38e7c5986a34f334e19b712c0aa525146dab8f0ff889b2ad16894241"): GenDelegPair(
                _kh("e6960dd671ee8d73de1a83d1345b661165dcddeba99623beef2f157a"),
                VRFVerKeyHash(
                    bytes.fromhex(
                        "fce31c6f3187531ee4a39aa743c24d22275f415a8895e9cd22c30c8a25cdef0d"
                    )
                ),
            )
        },
        sg_initial_funds=((addr, Coin(12157196)),),
        sg_staking=ShelleyGenesisStaking(
            sgs_pools=((_kh("f583a45e4947c102091b96170ef50ef0cf8edb62666193a2163247bb"), params),),
            sgs_stake=(
                (
                    _kh("83a192dec0e8da2188e520d0c536a69a747cf173a3df16a6daa94d86"),
                    _kh("649eda82bf644d34a6925f24ea4c4c36d27e51de1b44ef47e3560be7"),
                ),
            ),
        ),
        sg_extra_config=None,
    )


# ---------------------------------------------------------------------------
# expectedGenesis (Alonzo)
# ---------------------------------------------------------------------------

EXPECTED_PPARAMS: tuple[int, ...] = (
    197209, 0, 1, 1, 396231, 621, 0, 1, 150000, 1000, 0, 1, 150000, 32, 2477736, 29175, 4,
    29773, 100, 29773, 100, 29773, 100, 29773, 100, 29773, 100, 29773, 100, 100, 100, 29773,
    100, 150000, 32, 150000, 32, 150000, 32, 150000, 1000, 0, 1, 150000, 32, 150000, 1000, 0,
    8, 148000, 425507, 118, 0, 1, 1, 150000, 1000, 0, 8, 150000, 112536, 247, 1, 150000, 10000,
    1, 136542, 1326, 1, 1000, 150000, 1000, 1, 150000, 32, 150000, 32, 150000, 32, 1, 1, 150000,
    1, 150000, 4, 103599, 248, 1, 103599, 248, 1, 145276, 1366, 1, 179690, 497, 1, 150000, 32,
    150000, 32, 150000, 32, 150000, 32, 150000, 32, 150000, 32, 148000, 425507, 118, 0, 1, 1,
    61516, 11218, 0, 1, 150000, 32, 148000, 425507, 118, 0, 1, 1, 148000, 425507, 118, 0, 1, 1,
    2477736, 29175, 4, 0, 82363, 4, 150000, 5000, 0, 1, 150000, 32, 197209, 0, 1, 1, 150000, 32,
    150000, 32, 150000, 32, 150000, 32, 150000, 32, 150000, 32, 150000, 32, 3345831, 1, 1,
)  # fmt: skip
"""``expectedPParams`` (Alonzo/Golden.hs:344-512): the 166 PlutusV1 parameters."""


def expected_alonzo_genesis() -> AlonzoGenesis:
    """``expectedGenesis`` (Alonzo/Golden.hs:325-337)."""
    return AlonzoGenesis(
        ag_coins_per_utxo_word=Coin(34482),
        ag_plutus_v1_cost_model=mk_cost_model(Language.PlutusV1, EXPECTED_PPARAMS),
        ag_prices=Prices(_nonneg(Fraction("0.0577")), _nonneg(Fraction("0.0000721"))),
        ag_max_tx_ex_units=ExUnits(10000000, 10000000000),
        ag_max_block_ex_units=ExUnits(50000000, 40000000000),
        ag_max_val_size=5000,
        ag_collateral_percentage=150,
        ag_max_collateral_inputs=3,
        ag_extra_config=None,
    )


# ---------------------------------------------------------------------------
# expectedConwayGenesis
# ---------------------------------------------------------------------------


def expected_conway_genesis() -> ConwayGenesis:
    """``expectedConwayGenesis`` (Conway testlib Genesis.hs:53-139)."""
    member = "4e88cc2d27c364aaf90648a87dfb95f8ee103ba67fa1f12f5e86c42a"
    drep_key = KeyHashObj(_kh("78301005df84ba67fa1f12f95f8ee10335bc5e86c42afbc593ab4cdd"))
    drep_script = ScriptHashObj(_sh("01305df84b078ac5e86c42afbc593ab4cdd67fa1f12f95f8ee10335b"))
    u0 = _unit(Fraction(0))
    return ConwayGenesis(
        cg_upgrade_pparams=UpgradeConwayPParams(
            pool_voting_thresholds=PoolVotingThresholds(u0, u0, u0, u0, u0),
            drep_voting_thresholds=DRepVotingThresholds(u0, u0, u0, u0, u0, u0, u0, u0, u0, u0),
            committee_min_size=0,
            committee_max_term_length=EpochInterval(0),
            gov_action_lifetime=EpochInterval(0),
            gov_action_deposit=Coin(0),
            drep_deposit=Coin(0),
            drep_activity=EpochInterval(0),
            min_fee_ref_script_cost_per_byte=_nonneg(Fraction(0)),
            # zeroTestingCostModelV3 = mkCostModelConst PlutusV3 0
            # (libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Plutus.hs:84-94).
            plutus_v3_cost_model=mk_cost_model(
                Language.PlutusV3, [0] * cost_model_init_param_count(Language.PlutusV3)
            ),
        ),
        # def = Constitution (Anchor (Url "") def) SNothing.
        cg_constitution=Constitution(Anchor("", bytes(32)), None),  # type: ignore[arg-type]
        cg_committee=Committee(
            {KeyHashObj(_kh(member)): 1, ScriptHashObj(_sh(member)): 2}, _unit(Fraction(1, 2))
        ),
        cg_delegs=(
            (
                KeyHashObj(_kh("35bc5e86c42afbc593ab4cdd78301005df84ba67fa1f12f95f8ee103")),
                DelegVote(DRepAlwaysNoConfidence()),
            ),
            (KeyHashObj(_kh(member)), DelegVote(DRepAlwaysAbstain())),
            (
                KeyHashObj(_kh("5df84bcdd7a5f8ee93aafbc500b435bc5e83067fa1f12f9110386c42")),
                DelegStake(_kh("0335bc5e86c42afbc578301005df84ba67fa1f12f95f8ee193ab4cdd")),
            ),
            (
                KeyHashObj(_kh("8ee93a5df84bc42cdd7a5fafbc500b435bc5e83067fa1f12f9110386")),
                DelegStakeVote(
                    _kh("086c42afbc578301005df84ba67fa1f12f95f8ee193ab4cdd335bc5e"),
                    DRepAlwaysAbstain(),
                ),
            ),
            (
                KeyHashObj(_kh("df93ab435bc5eafbc500583067fa1f12f9110386c42cdd784ba5f8ee")),
                DelegVote(DRepScriptHash(drep_script.script_hash)),
            ),
            (
                ScriptHashObj(_sh("afbc5005df84ba5f8ee93ab435bc5e83067fa1f12f9c42cdd7110386")),
                DelegVote(DRepKeyHash(drep_key.key_hash)),
            ),
        ),
        cg_initial_dreps=(
            (drep_key, DRepState(1000, None, CompactCoin(5000), frozenset())),
            (
                drep_script,
                DRepState(300, Anchor("example.com", bytes(32)), CompactCoin(6000), frozenset()),  # type: ignore[arg-type]
            ),
        ),
        cg_extra_config=None,
    )
