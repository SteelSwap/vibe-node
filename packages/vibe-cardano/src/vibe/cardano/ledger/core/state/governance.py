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

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.cert_state import Obligations

__haskell_api__ = "Cardano.Ledger.State.Governance"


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
    """A prediction that may still change until it is solidified (CBOR ``[2, [] / [pp]]``).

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
    return future.pparams if isinstance(future, DefinitePParamsUpdate) else None


def next_epoch_pparams(gov_state: GovState) -> PParams:
    """The parameters that will be in force next epoch (current ones if no definite update).

    Haskell: Cardano.Ledger.State.Governance.nextEpochPParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:116-123).
    """
    updated = next_epoch_updated_pparams(gov_state)
    return gov_state.cur_pparams if updated is None else updated


def next_epoch_updated_pparams(gov_state: GovState) -> PParams | None:
    """The definite update to next epoch's parameters, if any.

    Haskell: Cardano.Ledger.State.Governance.nextEpochUpdatedPParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:125-133).
    """
    return known_future_pparams(gov_state.future_pparams)


def solidify_future_pparams(future: FuturePParams) -> FuturePParams:
    """Turn a potential update into a definite one (or into no update).

    Haskell: Cardano.Ledger.State.Governance.solidifyFuturePParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:135-140).
    """
    if isinstance(future, PotentialPParamsUpdate):
        if future.pparams is None:
            return NoPParamsUpdate()
        return DefinitePParamsUpdate(future.pparams)
    return future


def encode_future_pparams(future: FuturePParams, enc_pp: Callable[[Any], bytes]) -> bytes:
    """``EncCBOR (FuturePParams era)``: ``Sum`` tags 0/1/2 (Governance.hs:149-154).

    ``[0]``; ``[1, pp]``; ``[2, maybe]`` where the ``Maybe (PParams era)`` is
    ``encodeMaybe``: ``[]`` or ``[pp]``. ``enc_pp`` is the era's ``EncCBOR (PParams era)``.
    """
    if isinstance(future, NoPParamsUpdate):
        return b"\x81\x00"
    if isinstance(future, DefinitePParamsUpdate):
        return b"\x82\x01" + enc_pp(future.pparams)
    inner = b"\x80" if future.pparams is None else b"\x81" + enc_pp(future.pparams)
    return b"\x82\x02" + inner


def decode_future_pparams(d: Decoder, dec_pp: Callable[[Decoder], Any]) -> FuturePParams:
    """``DecCBOR (FuturePParams era)``: ``Summands "FuturePParams"`` (Governance.hs:156-161).

    Tag 0 has no field, tags 1 and 2 one (the list length must match); tag 2's field is
    ``decodeMaybe``. Any other tag fails. ``dec_pp`` is the era's ``DecCBOR (PParams era)``.
    """
    from vibe.cardano.binary.decoder import decode_maybe, decode_record_sum

    def by_tag(d: Decoder, tag: int) -> tuple[int, FuturePParams]:
        if tag == 0:
            return 1, NoPParamsUpdate()
        if tag == 1:
            return 2, DefinitePParamsUpdate(dec_pp(d))
        if tag == 2:
            return 2, PotentialPParamsUpdate(decode_maybe(d, dec_pp))
        raise DecoderErrorUnknownTag("FuturePParams", tag)

    return decode_record_sum(d, "FuturePParams", by_tag)
