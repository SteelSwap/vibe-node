"""Cardano.Ledger.Shelley.Governance -- ``ShelleyGovState``, the pre-Conway governance state.

``GovState era`` for Shelley through Babbage: the proposed protocol-parameter
updates of this epoch and the next, the current and previous parameters and
the prediction of next epoch's (``FuturePParams``). Its CBOR is a 5-field
record (``Rec``/``RecD``) at the era's protocol version, with the era's
``PParams`` and ``PParamsUpdate`` codecs.

The ``NewEpochState`` codec keeps a pre-Conway gov state as one undecoded term
(``ledger_state_codec.UndecodedGovState``); :func:`decode_shelley_gov_state`
types it for the era translations, and a typed state is written back with
:meth:`ShelleyGovState.to_cbor` (the bytes are the same: the
``LedgerState_*`` goldens, packages/vibe-cardano/tests/ledger/test_shelley_gov_state_golden.py).

Haskell: ``Cardano.Ledger.Shelley.Governance``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Governance.hs):
``ShelleyGovState`` and its ``EncCBOR``/``DecShareCBOR`` instances,
``emptyShelleyGovState``; ``FuturePParams`` (core ``State/Governance.hs:90-162``).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, NamedTuple

from vibe.cardano.binary.decoder import decode_full, decode_rec_d
from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.cert_state import Obligations
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    FuturePParams,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
    decode_future_pparams,
    encode_future_pparams,
)
from vibe.cardano.ledger.eras.shelley.pparams import (
    PParamsRecord,
    PParamsUpdateRecord,
    ProposedPPUpdates,
    decode_proposed_pp_updates,
    encode_proposed_pp_updates,
)

__all__ = [
    "ERA_GOV",
    "EraGov",
    "ShelleyGovState",
    "decode_shelley_gov_state",
    "empty_shelley_gov_state",
    "translate_future_pparams",
    "translate_shelley_gov_state",
]


@dataclass(frozen=True, slots=True)
class ShelleyGovState:
    """``data ShelleyGovState era`` (Governance.hs): the five ``sgs*`` fields in snake_case."""

    sgs_cur_proposals: ProposedPPUpdates
    sgs_future_proposals: ProposedPPUpdates
    sgs_cur_pparams: Any  # PParams era
    sgs_prev_pparams: Any  # PParams era
    sgs_future_pparams: FuturePParams

    @property
    def cur_pparams(self) -> Any:
        """``curPParamsGovStateL``."""
        return self.sgs_cur_pparams

    @property
    def prev_pparams(self) -> Any:
        """``prevPParamsGovStateL``."""
        return self.sgs_prev_pparams

    @property
    def future_pparams(self) -> FuturePParams:
        """``futurePParamsGovStateL``."""
        return self.sgs_future_pparams

    def obligation_gov_state(self) -> Obligations:
        """``obligationGovState = const mempty``: no deposits are held for governance before Conway."""
        z = Coin(0)
        return Obligations(z, z, z, z)

    def to_cbor(self, version: int) -> bytes:
        """``encode (Rec ShelleyGovState !> To ppup !> To fppup !> To pp !> To ppp !> To fpp)``.

        ``version`` is the era's ``eraProtVerLow`` (the ``NewEpochState``'s encoding version).
        """
        from vibe.cardano.binary.encoder import Encoder, serialize_encoding

        v = Version(version)
        e = Encoder(v)
        e.encode_list_len(5)
        encode_proposed_pp_updates(e, self.sgs_cur_proposals)
        encode_proposed_pp_updates(e, self.sgs_future_proposals)
        self.sgs_cur_pparams.enc_cbor(e)
        self.sgs_prev_pparams.enc_cbor(e)
        e.encode_pre_encoded(
            encode_future_pparams(
                self.sgs_future_pparams, lambda pp: serialize_encoding(v, pp.enc_cbor)
            )
        )
        return e.result()


class EraGov(NamedTuple):
    """An era's ``PParams`` and ``PParamsUpdate`` types and protocol versions.

    ``low``/``high`` are ``eraProtVerLow``/``eraProtVerHigh``
    (libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:95-132).
    """

    pparams: type[PParamsRecord]
    update: type[PParamsUpdateRecord]
    low: int
    high: int

    def empty_pparams(self) -> Any:
        """``emptyPParams @era``."""
        if self.low < 5:
            return self.pparams.empty(self.low)  # type: ignore[attr-defined]
        return self.pparams.empty()  # type: ignore[attr-defined]


def _era_gov() -> dict[str, EraGov]:
    from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams, AlonzoPParamsUpdate
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams, BabbagePParamsUpdate
    from vibe.cardano.ledger.eras.shelley.pparams import ShelleyPParams, ShelleyPParamsUpdate

    return {
        "Shelley": EraGov(ShelleyPParams, ShelleyPParamsUpdate, 2, 2),
        "Allegra": EraGov(ShelleyPParams, ShelleyPParamsUpdate, 3, 3),
        "Mary": EraGov(ShelleyPParams, ShelleyPParamsUpdate, 4, 4),
        "Alonzo": EraGov(AlonzoPParams, AlonzoPParamsUpdate, 5, 6),
        "Babbage": EraGov(BabbagePParams, BabbagePParamsUpdate, 7, 8),
    }


#: The pre-Conway eras' governance types, by era name (``EraCodec.name``).
ERA_GOV: MappingProxyType[str, EraGov] = MappingProxyType(_era_gov())


def empty_shelley_gov_state(era: str) -> ShelleyGovState:
    """``emptyShelleyGovState``: no proposals, ``emptyPParams`` twice, ``NoPParamsUpdate``."""
    empty = ERA_GOV[era].empty_pparams()
    return ShelleyGovState(
        MappingProxyType({}), MappingProxyType({}), empty, empty, NoPParamsUpdate()
    )


def dec_shelley_gov_state(d: Decoder, era: str) -> ShelleyGovState:
    """``decShareCBOR``: ``RecD ShelleyGovState <! From <! From <! From <! From <! From``."""
    g = ERA_GOV[era]

    def update(d: Decoder) -> PParamsUpdateRecord:
        return g.update.decode(d, g.high)

    def body(d: Decoder) -> ShelleyGovState:
        return ShelleyGovState(
            decode_proposed_pp_updates(d, update),
            decode_proposed_pp_updates(d, update),
            g.pparams.decode(d),
            g.pparams.decode(d),
            decode_future_pparams(d, g.pparams.decode),
        )

    return decode_rec_d(d, 5, body)


def decode_shelley_gov_state(data: bytes, era: str) -> ShelleyGovState:
    """``decodeFull`` of an era's ``ShelleyGovState`` at its ``eraProtVerLow``."""
    return decode_full(
        Version(ERA_GOV[era].low), "ShelleyGovState", lambda d: dec_shelley_gov_state(d, era), data
    )


# ---------------------------------------------------------------------------
# translateEra
# ---------------------------------------------------------------------------


def translate_future_pparams(
    fpp: FuturePParams, translate_pp: Callable[[Any], Any]
) -> FuturePParams:
    """``TranslateEra era FuturePParams``: the same constructor, its parameters translated."""
    if isinstance(fpp, NoPParamsUpdate):
        return fpp
    if isinstance(fpp, DefinitePParamsUpdate):
        return DefinitePParamsUpdate(translate_pp(fpp.pparams))
    if fpp.pparams is None:
        return PotentialPParamsUpdate(None)
    return PotentialPParamsUpdate(translate_pp(fpp.pparams))


def translate_shelley_gov_state(
    gs: ShelleyGovState,
    translate_pp: Callable[[Any], Any],
    translate_ppu: Callable[[Any], Any],
) -> ShelleyGovState:
    """``TranslateEra era ShelleyGovState`` (every pre-Conway ``Translation.hs``).

    Both proposal maps translate each update (``translateEra ProposedPPUpdates``),
    the current, previous and future parameters with ``translate_pp``.
    """
    return ShelleyGovState(
        MappingProxyType({k: translate_ppu(v) for k, v in gs.sgs_cur_proposals.items()}),
        MappingProxyType({k: translate_ppu(v) for k, v in gs.sgs_future_proposals.items()}),
        translate_pp(gs.sgs_cur_pparams),
        translate_pp(gs.sgs_prev_pparams),
        translate_future_pparams(gs.sgs_future_pparams, translate_pp),
    )
