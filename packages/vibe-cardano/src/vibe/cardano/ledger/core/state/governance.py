"""Era governance-state class: contract for ``Cardano.Ledger.State.Governance``.

``GovState era`` is an associated type of ``EraGov``; it is a Protocol here. The
Conway record ``ConwayGovState`` is in ``ledger.eras.conway.governance.state``.

Haskell: Cardano.Ledger.State.Governance
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``PParams`` (the era's protocol parameters; m7.4.0a
``ledger.eras.conway.pparams.ConwayPParams`` for Conway).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.cert_state import Obligations

__haskell_api__ = "Cardano.Ledger.State.Governance"

_OWNER = "m7.4.3-conway-gov-types"


@dataclass(frozen=True, slots=True)
class NoPParamsUpdate:
    """There will definitely be no protocol-parameter update (CBOR ``[0]``).

    Haskell: Cardano.Ledger.State.Governance.NoPParamsUpdate
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:90-102).
    """


@dataclass(frozen=True, slots=True)
class DefinitePParamsUpdate:
    """These parameters will be adopted at the next epoch boundary (CBOR ``[1, pp]``).

    Haskell: Cardano.Ledger.State.Governance.DefinitePParamsUpdate
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:90-102).
    """

    pparams: PParams


@dataclass(frozen=True, slots=True)
class PotentialPParamsUpdate:
    """A prediction that may still change until it is solidified (CBOR ``[2, pp / null]``).

    Haskell keeps this field lazy (a thunk forced two stability windows before the epoch
    end by ``solidifyNextEpochPParams``); the port computes it when it is solidified.

    Haskell: Cardano.Ledger.State.Governance.PotentialPParamsUpdate
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:90-102).
    """

    pparams: PParams | None


type FuturePParams = NoPParamsUpdate | DefinitePParamsUpdate | PotentialPParamsUpdate
"""Next epoch's protocol parameters; union order is the Haskell constructor (CBOR tag) order.

Haskell: Cardano.Ledger.State.Governance.FuturePParams
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:90-102,
codec :150-162).
"""


class GovState(Protocol):
    """The era's governance state (``GovState era``) with its ``EraGov`` operations.

    Haskell: Cardano.Ledger.State.Governance.EraGov
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:44-88).
    """

    @property
    def cur_pparams(self) -> PParams:
        """``curPParamsGovStateL``."""
        ...

    @property
    def prev_pparams(self) -> PParams:
        """``prevPParamsGovStateL``."""
        ...

    @property
    def future_pparams(self) -> FuturePParams:
        """``futurePParamsGovStateL``."""
        ...

    def obligation_gov_state(self) -> Obligations:
        """Deposits held by governance (``obligationGovState``)."""
        ...


def known_future_pparams(future: FuturePParams) -> PParams | None:
    """The parameters of a definite update, else ``None``.

    Haskell: Cardano.Ledger.State.Governance.knownFuturePParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:109-114).
    """
    raise NotImplementedError(_OWNER)


def next_epoch_pparams(gov_state: GovState) -> PParams:
    """The parameters that will be in force next epoch (current ones if no definite update).

    Haskell: Cardano.Ledger.State.Governance.nextEpochPParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:116-123).
    """
    raise NotImplementedError(_OWNER)


def next_epoch_updated_pparams(gov_state: GovState) -> PParams | None:
    """The definite update to next epoch's parameters, if any.

    Haskell: Cardano.Ledger.State.Governance.nextEpochUpdatedPParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:125-133).
    """
    raise NotImplementedError(_OWNER)


def solidify_future_pparams(future: FuturePParams) -> FuturePParams:
    """Turn a potential update into a definite one (or into no update).

    Haskell: Cardano.Ledger.State.Governance.solidifyFuturePParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:135-140).
    """
    raise NotImplementedError(_OWNER)
