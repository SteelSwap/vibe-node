"""The ledger state records: contract for ``Cardano.Ledger.Shelley.LedgerState``.

``NewEpochState`` is what consensus wraps (``ShelleyLedgerState.shelleyLedgerState``)
and what LedgerDB snapshots serialize. The records are Conway-instantiated: the
era-indexed fields hold the Conway types (``ConwayGovState``, ``ConwayCertState``,
``ConwayInstantStake``) and ``stashed_avvm_addresses`` is ``()`` (``None``) for every
era after Shelley (``type family StashedAVVMAddresses``, Types.hs:357-359).

The field order of every record is the Haskell constructor order. The CBOR field
order is the same except for ``LedgerState``, which encodes the cert state first
(``instance EncCBOR (LedgerState era)``, Types.hs:498-509); m7.4.4/m7.4.19 own the codecs.

The in-memory ``NewEpochState`` holds no UTxO: ``utxos_utxo`` is ``EMPTY_UTXO`` and the
UTxO is the LedgerDB table (decision A2, as Haskell's LedgerDB V2 holds
``l blk EmptyMK`` plus a tables handle; ``consensus.ledger.tables``). The large
credential-keyed maps (accounts, instant stake, DReps) are ``StateMap``s
(``ledger.core.state.state_map``), in memory or in the SQLite store of decision A3
(VNODE-18, ``ledger.state_store``), which also holds the pools' and DReps' delegator
sets; the small maps are plain mappings.

Haskell: Cardano.Ledger.Shelley.LedgerState.Types, re-exported by
Cardano.Ledger.Shelley.LedgerState
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs).

Names used in annotations only, never imported: they live in modules that are not
contracts, and a contract imports only contracts (``tests/contracts/test_api_layering.py``).
``NonMyopic`` (``ledger.eras.shelley.pool_rank``, ``Cardano.Ledger.Shelley.PoolRank``);
``PulsingRewUpdate`` (``ledger.eras.shelley.reward_update``,
``Cardano.Ledger.Shelley.RewardUpdate``); ``ConwayInstantStake``
(``ledger.eras.conway.state.stake``); ``ConwayCertState``
(``ledger.eras.conway.state.cert_state``); ``UTxOTables`` (``consensus.ledger.tables``).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.core.state.snapshots import SnapShots
from vibe.cardano.ledger.core.state.utxo import UTxO

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import BlocksMade
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.cert_state import Obligations
    from vibe.cardano.ledger.core.state.governance import FuturePParams
    from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__haskell_api__ = "Cardano.Ledger.Shelley.LedgerState"


@dataclass(frozen=True, slots=True)
class UTxOState:
    """UTxO, deposit pot, fee pot, governance state, instant stake and donations.

    Invariant (the Haskell comment on ``data UTxOState``, Types.hs:192-198):
    ``utxos_instant_stake`` is the stake of ``utxos_utxo``, maintained incrementally by
    the UTXO rule.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.UTxOState
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:198-206,
    codec :248-284).
    """

    utxos_utxo: UTxO
    utxos_deposited: Coin
    utxos_fees: Coin
    utxos_gov_state: ConwayGovState
    utxos_instant_stake: ConwayInstantStake
    utxos_donation: Coin


@dataclass(frozen=True, slots=True)
class LedgerState:
    """The state the LEDGER rule threads through: UTxO state and certificate state.

    Encoded as ``[cert_state, utxo_state]`` (cert state first, for sharing).

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.LedgerState
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:446-452,
    codec :498-530).
    """

    ls_utxo_state: UTxOState
    ls_cert_state: ConwayCertState


@dataclass(frozen=True, slots=True)
class EpochState:
    """Treasury/reserves, ledger state, stake snapshots and pool-ranking data.

    Encoded as ``[chain_account_state, ledger_state, snapshots, non_myopic]``.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.EpochState
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:66-76,
    codec :128-161).
    """

    es_chain_account_state: ChainAccountState
    es_l_state: LedgerState
    es_snapshots: SnapShots
    es_non_myopic: NonMyopic


@dataclass(frozen=True, slots=True)
class NewEpochState:
    """The whole ledger state of one era; encoded as a 7-element list in this field order.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.NewEpochState
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:301-331,
    codec :388-425).
    """

    nes_el: int
    nes_bprev: BlocksMade
    nes_bcur: BlocksMade
    nes_es: EpochState
    nes_ru: PulsingRewUpdate | None
    nes_pd: PoolDistr
    stashed_avvm_addresses: None


def encode_new_epoch_state(nes: NewEpochState, tables: UTxOTables | None = None) -> bytes:
    """``EncCBOR (NewEpochState era)`` for Conway (the inner ledger state of a snapshot).

    With the LedgerDB ``tables``, the UTxO field is written from them (the stowed
    state's bytes); without, the state's own UTxO, empty in memory.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types, ``EncCBOR (NewEpochState era)``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:388-405).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import (
        encode_new_epoch_state as impl,
    )

    return impl(nes, CONWAY, tables)


def decode_new_epoch_state(data: bytes) -> NewEpochState:
    """``DecCBOR (NewEpochState era)`` for Conway; rejects trailing bytes and bad layouts.

    Plan §2.3 #14: m7.6.4 owns the snapshot container, m7.3.14 the HFC telescope and
    ``ExtLedgerState`` envelope; this decodes only the ``NewEpochState`` inside.

    The result holds whatever UTxO the bytes hold (Haskell's ``DecCBOR``); call
    ``consensus.ledger.tables.unstow_ledger_tables`` to move it into a table.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types, ``DecCBOR (NewEpochState era)``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:407-425).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import (
        decode_new_epoch_state as impl,
    )

    return impl(data, CONWAY)


def total_obligation(cert_state: ConwayCertState, gov_state: ConwayGovState) -> Coin:
    """Sum of all deposits the system owes (certificates and governance).

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.totalObligation
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:678-679).
    """
    from vibe.cardano.ledger.core.state.cert_state import sum_obligation

    return sum_obligation(all_obligations(cert_state, gov_state))


def all_obligations(cert_state: ConwayCertState, gov_state: ConwayGovState) -> Obligations:
    """Deposits owed, by kind.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.allObligations
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:674-676).
    """
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.cert_state import Obligations

    c = cert_state.obligation_cert_state()
    g = gov_state.obligation_gov_state()
    return Obligations(
        Coin(c.obl_stake.un_coin + g.obl_stake.un_coin),
        Coin(c.obl_pool.un_coin + g.obl_pool.un_coin),
        Coin(c.obl_drep.un_coin + g.obl_drep.un_coin),
        Coin(c.obl_proposal.un_coin + g.obl_proposal.un_coin),
    )


def pot_equals_obligation(cert_state: ConwayCertState, utxo_state: UTxOState) -> bool:
    """Whether the deposit pot equals the total obligation (a ledger invariant).

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.potEqualsObligation
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:664-671).
    """
    return total_obligation(cert_state, utxo_state.utxos_gov_state) == utxo_state.utxos_deposited


def cur_pparams_epoch_state(es: EpochState) -> ConwayPParams:
    """The protocol parameters in force: ``curPParamsEpochStateL``.

    ``epochStateGovStateL . curPParamsGovStateL``: the gov state's
    ``cgsCurPParams``. Consensus reads it for the ledger view (``getPParams``)
    and the ledger forecast reads it for the chain checks (``mkBabbageForecast``).

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.curPParamsEpochStateL
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:613-614).
    """
    return _gov_state_pparams(es.es_l_state.ls_utxo_state.utxos_gov_state)[0]


def future_pparams_epoch_state(es: EpochState) -> FuturePParams:
    """Next epoch's protocol parameters: ``futurePParamsEpochStateL``.

    Haskell: Cardano.Ledger.Shelley.LedgerState.Types.futurePParamsEpochStateL
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs:619-620).
    """
    return _gov_state_pparams(es.es_l_state.ls_utxo_state.utxos_gov_state)[1]


_pparams_cache: tuple[bytes, tuple[Any, Any]] | None = None


def _gov_state_pparams(gov: Any) -> tuple[ConwayPParams, FuturePParams]:
    """``cgsCurPParams`` and ``cgsFuturePParams`` of a Conway gov state, however it is held.

    A typed ``ConwayGovState`` answers directly: the ``NewEpochState`` codec decodes a
    Conway gov state in place at load (M7.4.3b). The two other forms, the store-held
    ``StoredPulserGovState`` (its pulser's ``psDRepState`` in the state store) and an
    explicitly built ``UndecodedGovState``, are read read-only from their bytes: the
    7-field ``decodeRecordNamedT "ConwayGovState"`` record
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:341-356),
    proposals, committee and constitution skipped whole, then ``cgsCurPParams`` with
    the ledger's ``ConwayPParams`` decoder, ``cgsPrevPParams`` skipped,
    ``cgsFuturePParams`` with ``decode_future_pparams`` (Elder's route (b) of
    2026-12-23, first written for the HFC transition check in plan module 3.12). The
    store restore decodes every field of the record at load as well (M7.4.3b), so the
    projection gives the parameters Haskell reads. The last answer is cached: the
    forecast and every summary ask for it.
    """
    global _pparams_cache
    if hasattr(gov, "cgs_cur_pparams"):
        return gov.cgs_cur_pparams, gov.cgs_future_pparams
    from vibe.cardano.binary.decoder import VersionedDecoder, decode_full, enforce_size
    from vibe.cardano.ledger.core.state.governance import decode_future_pparams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY, UndecodedGovState
    from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState

    if isinstance(gov, UndecodedGovState):
        raw, whole = gov.raw, True
    elif isinstance(gov, StoredPulserGovState):
        raw, whole = gov.head, False  # the record header and its first six fields
    else:
        raise TypeError(f"not a Conway gov state: {type(gov).__name__}")
    if _pparams_cache is not None and _pparams_cache[0] is raw:
        return _pparams_cache[1]

    def dec_pp(d: Any) -> ConwayPParams:
        _, term = d.with_slice(lambda d: d.skip_term())
        return ConwayPParams.from_cbor(bytes(term), d.version)

    def body(d: Any) -> tuple[ConwayPParams, FuturePParams]:
        enforce_size(d, "ConwayGovState", 7)
        for _ in range(3):  # proposals, committee, constitution
            d.skip_term()
        cur = dec_pp(d)
        d.skip_term()  # prevPParams
        future = decode_future_pparams(d, dec_pp)
        if whole:
            d.skip_term()  # the DRep pulsing state
        return cur, future

    if whole:
        out = decode_full(CONWAY.version, "ConwayGovState", body, raw)
    else:
        out = body(VersionedDecoder(raw, CONWAY.version))
    _pparams_cache = (raw, out)
    return out
