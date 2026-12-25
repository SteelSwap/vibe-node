"""What the TPraos protocol reads from the ledger: ``Cardano.Protocol.TPraos.API``.

Only the ledger view record is here. Consensus translates it into a
``PraosLedgerView`` when a forecast crosses from a TPraos era into a Praos one
(``translate_ledger_view_from_tpraos``, ``consensus.protocol.praos``). Building
it from a ledger forecast (``forecastToTPraosLedgerView``, API.hs:287-302,
which needs the TPraos-only forecast fields of ``ShelleyEraForecast``) and the
TPraos header checks that consume it come with TPraos validation (plan module
3.18, DEFER-LOW).

Haskell: Cardano.Protocol.TPraos.API
(vendor/cardano-ledger-protocol/libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/API.hs).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Nonce, UnitInterval
    from vibe.cardano.ledger.core.keys import GenDelegs
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.eras.shelley.api.validation import ChainChecksPParams

__all__ = ["TPraosLedgerView"]


@dataclass(frozen=True, slots=True)
class TPraosLedgerView:
    """Data required by the TPraos protocol from the Shelley ledger.

    Haskell: ``data TPraosLedgerView = TPraosLedgerView {tplvD, tplvExtraEntropy,
    tplvPoolDistr, tplvGenDelegs, tplvChainChecks}``
    (vendor/cardano-ledger-protocol/libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/API.hs:276-285).

    Attributes:
        tplv_d: ``tplvD``: the decentralisation parameter (``UnitInterval``).
        tplv_extra_entropy: ``tplvExtraEntropy``.
        tplv_pool_distr: ``tplvPoolDistr``: the stake distribution, sigma as exact rationals.
        tplv_gen_delegs: ``tplvGenDelegs``.
        tplv_chain_checks: ``tplvChainChecks``: max header size, max body size,
            protocol version.
    """

    tplv_d: UnitInterval
    tplv_extra_entropy: Nonce
    tplv_pool_distr: PoolDistr
    tplv_gen_delegs: GenDelegs
    tplv_chain_checks: ChainChecksPParams
