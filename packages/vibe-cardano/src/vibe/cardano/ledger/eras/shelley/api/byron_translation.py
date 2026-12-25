"""Cardano.Ledger.Shelley.API.ByronTranslation -- the first Shelley ``NewEpochState``.

At the Byron/Shelley boundary the Shelley ledger starts from the Byron UTxO
and the Shelley genesis: the genesis protocol parameters as current and
previous, the genesis delegations, ``maxLovelaceSupply`` minus the UTxO in
the reserves, and the redeem (AVVM) outputs stashed for the Shelley/Allegra
boundary.

vibe holds no Byron ledger or Byron address type (DEFER-LOW, plan module
4.27), so only an empty Byron UTxO is translated: a Byron genesis with
neither non-AVVM nor AVVM balances. A non-empty Byron UTxO raises
:class:`ByronUTxONotTranslated` (gap "the Byron to Shelley translation
handles only an empty Byron UTxO and an empty AVVM stash",
docs/specs/gaps/consensus.md).

Haskell: ``Cardano.Ledger.Shelley.API.ByronTranslation``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/ByronTranslation.hs):
``translateToShelleyLedgerState``, ``translateToShelleyLedgerStateFromUtxo``;
``FromByronTranslationContext`` and ``toFromByronTranslationContext``
(.../Shelley/API/Types.hs, Genesis.hs).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import BlocksMade, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin
from vibe.cardano.ledger.core.keys import GenDelegPair, GenDelegs
from vibe.cardano.ledger.core.state.cert_state import DState, InstantaneousRewards, PState
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.core.state.snapshots import empty_snap_shots
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.eras.shelley.governance import ShelleyGovState
from vibe.cardano.ledger.eras.shelley.ledger_state import (
    EpochState,
    LedgerState,
    NewEpochState,
    UTxOState,
)
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic
from vibe.cardano.ledger.eras.shelley.pparams import ShelleyPParams
from vibe.cardano.ledger.eras.shelley.state import (
    ShelleyAccounts,
    ShelleyCertState,
    ShelleyInstantStake,
)

__all__ = [
    "BYRON_OWNER",
    "ByronUTxONotTranslated",
    "FromByronTranslationContext",
    "shelley_pparams_from_genesis",
    "to_from_byron_translation_context",
    "translate_to_shelley_ledger_state_from_utxo",
]

BYRON_OWNER = "m7.4.27-byron-ledger-pbft"


class ByronUTxONotTranslated(NotImplementedError):
    """A Byron UTxO with outputs reached the Byron/Shelley (or Shelley/Allegra AVVM) translation.

    Translating it needs the Byron ``TxIn``/``TxOut`` and bootstrap-address
    types (``translateUTxOByronToShelley``, ``isBootstrapRedeemer``), which
    are the Byron ledger's (DEFER-LOW, m7.4.27). Not a validity verdict.
    """

    def __init__(self, what: str) -> None:
        super().__init__(f"{what} ({BYRON_OWNER})")


@dataclass(frozen=True, slots=True)
class FromByronTranslationContext:
    """``FromByronTranslationContext { fbtcGenDelegs, fbtcProtocolParams, fbtcMaxLovelaceSupply }``."""

    fbtc_gen_delegs: Mapping[KeyHash, GenDelegPair]
    fbtc_protocol_params: ShelleyPParams
    fbtc_max_lovelace_supply: int


def shelley_pparams_from_genesis(gpp: Any) -> ShelleyPParams:
    """The genesis file's Shelley parameters (``sgProtocolParams :: PParams ShelleyEra``) as the record.

    vibe's genesis contract holds them as ``ShelleyGenesisPParams``
    (``ledger.eras.shelley.genesis``, the same 17 fields); this is that
    record under the ``spp*`` names (gap "the Shelley genesis keeps its own
    parameter record", docs/specs/gaps/ledger.md).
    """
    return ShelleyPParams(
        spp_tx_fee_per_byte=gpp.tx_fee_per_byte,
        spp_tx_fee_fixed=gpp.tx_fee_fixed,
        spp_max_b_b_size=gpp.max_bb_size,
        spp_max_tx_size=gpp.max_tx_size,
        spp_max_b_h_size=gpp.max_bh_size,
        spp_key_deposit=gpp.key_deposit,
        spp_pool_deposit=gpp.pool_deposit,
        spp_e_max=gpp.e_max,
        spp_n_opt=gpp.n_opt,
        spp_a0=gpp.a0,
        spp_rho=gpp.rho,
        spp_tau=gpp.tau,
        spp_d=gpp.d,
        spp_extra_entropy=gpp.extra_entropy,
        spp_protocol_version=gpp.protocol_version,
        spp_min_u_tx_o_value=gpp.min_utxo_value,
        spp_min_pool_cost=gpp.min_pool_cost,
    )


def to_from_byron_translation_context(sg: Any) -> FromByronTranslationContext:
    """``toFromByronTranslationContext``: the genesis delegations, parameters and supply of ``sg``."""
    return FromByronTranslationContext(
        fbtc_gen_delegs=sg.sg_gen_delegs,
        fbtc_protocol_params=shelley_pparams_from_genesis(sg.sg_protocol_params),
        fbtc_max_lovelace_supply=sg.sg_max_lovelace_supply,
    )


def translate_to_shelley_ledger_state_from_utxo(
    ctx: FromByronTranslationContext, epoch_no: int, utxo_byron: Mapping[Any, Any]
) -> NewEpochState:
    """``translateToShelleyLedgerStateFromUtxo`` for an empty Byron UTxO.

    ``nesEL = epochNo``; no blocks made; ``nesRu = SNothing``; ``nesPd = def``;
    reserves ``maxLovelaceSupply - sumCoinUTxO utxo``, treasury 0;
    ``emptySnapShots``; ``NonMyopic def``; the gov state ``emptyGovState``
    with the genesis parameters as current and previous; ``utxosInstantStake
    = mempty``; ``DState`` of the genesis delegations; ``mkShelleyCertState
    def dState``; the stashed AVVM addresses are the redeem outputs of the
    (empty) UTxO.
    """
    if utxo_byron:
        raise ByronUTxONotTranslated("translateUTxOByronToShelley of a non-empty Byron UTxO")
    empty: Mapping[Any, Any] = MappingProxyType({})
    utxo = UTxO(empty)
    pp = ctx.fbtc_protocol_params
    gov = ShelleyGovState(empty, empty, pp, pp, _no_update())
    d_state = DState(
        ds_accounts=ShelleyAccounts({}, {}),
        ds_future_gen_delegs=empty,
        ds_gen_delegs=GenDelegs(MappingProxyType(dict(ctx.fbtc_gen_delegs))),
        ds_i_rewards=InstantaneousRewards(empty, empty, DeltaCoin(0), DeltaCoin(0)),
    )
    reserves = Coin(ctx.fbtc_max_lovelace_supply)  # minus sumCoinUTxO of the empty UTxO
    return NewEpochState(
        nes_el=epoch_no,
        nes_bprev=BlocksMade(),
        nes_bcur=BlocksMade(),
        nes_es=EpochState(
            es_chain_account_state=ChainAccountState(cas_treasury=Coin(0), cas_reserves=reserves),
            es_l_state=LedgerState(
                ls_utxo_state=UTxOState(
                    utxos_utxo=utxo,
                    utxos_deposited=Coin(0),
                    utxos_fees=Coin(0),
                    utxos_gov_state=gov,
                    utxos_instant_stake=ShelleyInstantStake({}, {}),
                    utxos_donation=Coin(0),
                ),
                ls_cert_state=ShelleyCertState(
                    shelley_cert_p_state=PState(empty, empty, empty, empty),
                    shelley_cert_d_state=d_state,
                ),
            ),
            es_snapshots=empty_snap_shots(),
            es_non_myopic=NonMyopic(empty, Coin(0)),
        ),
        nes_ru=None,
        # def :: PoolDistr = PoolDistr mempty (knownNonZeroCoin @1).
        nes_pd=PoolDistr(empty, unsafe_non_zero(Coin(1))),
        stashed_avvm_addresses=utxo,
    )


def _no_update() -> Any:
    from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate

    return NoPParamsUpdate()
