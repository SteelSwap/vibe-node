"""CBOR of ``NewEpochState`` and the records inside it, for Conway and for Shelley.

``NewEpochState`` is what a LedgerDB snapshot stores (inside the consensus envelope,
which m7.3.14 and m7.6.4 own). The codec here is the Haskell instance chain:

``NewEpochState`` → ``EpochState`` → ``LedgerState`` (cert state first) →
``UTxOState`` (UTxO map with MemPack keys and values) → era cert state, gov state,
instant stake; plus ``SnapShots``, ``NonMyopic``, ``PoolDistr``, ``BlocksMade``.

An era is described by an ``EraCodec``: the protocol version the state is encoded at
(``toEraCBOR``/``fromEraCBOR``: ``eraProtVerLow``, 9 for Conway and 2 for Shelley),
the ``TxOut`` MemPack instance, and the era's cert-state and instant-stake codecs.

The UTxO (``utxosUtxo``) is the LedgerDB table, not part of the in-memory state
(decision A2; ``consensus.ledger.tables``). Decoding is Haskell's ``DecCBOR``: it
returns the UTxO the bytes hold (a golden's, or the empty map of a V2 snapshot's
state file), which ``unstow_ledger_tables`` then moves out. Encoding with ``tables``
writes the table into the ``utxosUtxo`` field while streaming, as
``stowLedgerTables`` followed by ``toCBOR`` would, without building a stowed state.

``nesRu`` is typed: a ``PulsingRewUpdate`` (``Pulsing`` or ``Complete``) with its own
codecs (``ledger.eras.shelley.reward_update``, m7.4.15a), read and written at the
era's version like every other field. So an era translation writes it at the new
era's encoding (a Conway ``Set`` gets tag 258), as Haskell's ``encCBOR`` does.

One field is carried as one undecoded, well-formed CBOR term until its owners' types
land (re-encoding writes the same bytes back; decoded with a store, the Conway gov
state's completed DRep pulser ``psDRepState`` is the exception: it goes to the store,
the rest of the record stays bytes, ``state_store.snapshots``): the governance state
(``ConwayGovState`` / ``ShelleyGovState``). m7.4.3 owns the Conway
proposals/committee/constitution types and m7.4.2 the protocol parameters. A typed
state (what an era translation builds, m7.3.15) is written with its own codec:
``ShelleyGovState.to_cbor`` (``ledger.eras.shelley.governance``) or
``encode_conway_gov_state``.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs
(``EpochState`` codec :128-161, ``UTxOState`` :248-284, ``NewEpochState`` :388-425,
``LedgerState`` :498-530); ``toEraCBOR``/``fromEraCBOR``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:233-262).
"""

from __future__ import annotations

import mmap
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_full,
    decode_map,
    decode_record_named,
    decode_strict_maybe,
)
from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    UndecodedTerm,
    dec_blocks_made,
    dec_chain_account_state,
    dec_coin,
    dec_pool_distr,
    dec_snap_shots,
    enc_blocks_made,
    enc_chain_account_state,
    enc_coin,
    enc_pool_distr,
    enc_snap_shots,
    enc_undecoded,
)
from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes
from vibe.cardano.ledger.core.tx_out import (
    CompactTxOut,
    MemPackError,
    TxOutEra,
    pack_tx_in,
    unpack_tx_in,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import (
    EpochState,
    LedgerState,
    NewEpochState,
    UTxOState,
)
from vibe.cardano.ledger.eras.shelley.pool_rank import dec_non_myopic, enc_non_myopic
from vibe.cardano.ledger.eras.shelley.reward_update import (
    dec_pulsing_rew_update,
    enc_pulsing_rew_update,
)

if TYPE_CHECKING:
    from vibe.cardano.consensus.ledger.tables import UTxOTables

__all__ = [
    "ALLEGRA",
    "ALONZO",
    "BABBAGE",
    "CONWAY",
    "MARY",
    "SHELLEY",
    "EraCodec",
    "UndecodedGovState",
    "decode_new_epoch_state",
    "encode_new_epoch_state",
    "dec_utxo_mempack",
    "enc_utxo_mempack",
    "enc_utxo_tables_mempack",
]

D = VersionedDecoder

_GOV_OWNER = "m7.4.3-conway-gov-types"


@dataclass(frozen=True, slots=True)
class UndecodedGovState(UndecodedTerm):
    """The era's ``GovState`` as one undecoded term, until m7.4.3's typed codec lands."""

    def obligation_gov_state(self) -> Any:
        """``obligationGovState`` needs the proposals, which this does not decode."""
        raise NotImplementedError(self.owner)


@dataclass(frozen=True, slots=True)
class EraCodec:
    """How one era's ``NewEpochState`` is laid out.

    ``stashed_avvm`` is ``"null"`` for every era after Shelley (``StashedAVVMAddresses
    = ()``, Types.hs:357-359); Shelley's is a ``UTxO`` kept undecoded.
    """

    name: str
    version: int
    tx_out_era: TxOutEra
    dec_cert_state: Callable[[D, Interns], Any]
    enc_cert_state: Callable[[Enc, Any], None]
    dec_instant_stake: Callable[[D, Interns], Any]
    enc_instant_stake: Callable[[Enc, Any], None]
    stashed_avvm: str


def _conway() -> EraCodec:
    from vibe.cardano.ledger.eras.conway.state.cert_state import (
        dec_conway_cert_state,
        enc_conway_cert_state,
    )
    from vibe.cardano.ledger.eras.conway.state.stake import (
        dec_conway_instant_stake,
        enc_conway_instant_stake,
    )

    return EraCodec(
        "Conway",
        9,
        TxOutEra.CONWAY,
        dec_conway_cert_state,
        enc_conway_cert_state,
        dec_conway_instant_stake,
        enc_conway_instant_stake,
        "null",
    )


def _shelley_based(name: str, version: int, tx_out_era: TxOutEra, stashed: str) -> EraCodec:
    """Shelley to Babbage: ``ShelleyCertState`` with ``ShelleyAccounts``, ``ShelleyInstantStake``."""
    from vibe.cardano.ledger.eras.shelley.state import (
        dec_shelley_cert_state,
        dec_shelley_instant_stake,
        enc_shelley_cert_state,
        enc_shelley_instant_stake,
    )

    return EraCodec(
        name,
        version,
        tx_out_era,
        dec_shelley_cert_state,
        enc_shelley_cert_state,
        dec_shelley_instant_stake,
        enc_shelley_instant_stake,
        stashed,
    )


CONWAY = _conway()
# eraProtVerLow: Shelley 2, Allegra 3, Mary 4, Alonzo 5, Babbage 7
# (vendor/cardano-ledger/libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:95-132).
SHELLEY = _shelley_based("Shelley", 2, TxOutEra.SHELLEY, "utxo")
ALLEGRA = _shelley_based("Allegra", 3, TxOutEra.ALLEGRA, "null")
MARY = _shelley_based("Mary", 4, TxOutEra.MARY, "null")
ALONZO = _shelley_based("Alonzo", 5, TxOutEra.ALONZO, "null")
BABBAGE = _shelley_based("Babbage", 7, TxOutEra.BABBAGE, "null")


# ---------------------------------------------------------------------------
# UTxO with MemPack keys and values
# ---------------------------------------------------------------------------


def _tx_in_ord(t: TxIn) -> tuple[bytes, int]:
    """``Ord TxIn``: transaction id, then index (TxIn.hs:57-62)."""
    return (tx_in_id_bytes(t), t.index)


def _dec_mem_pack(d: D, what: str, unpack: Callable[[bytes], Any]) -> Any:
    """``decodeMemPack``: a byte string whose contents ``unpack`` fully (Decoding.hs:275-276)."""
    raw = d.decode_byte_array()
    try:
        return unpack(raw)
    except MemPackError as err:
        d.fail(f"{what}: {err}")


def _dec_tx_in(d: D) -> TxIn:
    """``DecShareCBOR TxIn``: MemPack bytes, or the CBOR ``[txid, ix]`` (TxIn.hs:130-142)."""
    t = d.peek_token_type()
    if t in (TokenType.BYTES, TokenType.BYTES_INDEF):
        return _dec_mem_pack(d, "TxIn", unpack_tx_in)

    def body(d: D) -> TxIn:
        return TxIn(d.decode_fixed_sized(32), d.decode_word16())  # type: ignore[arg-type]

    return decode_record_named(d, "TxIn", lambda _t: 2, body)


def _dec_tx_out(d: D, era: TxOutEra) -> CompactTxOut:
    """``DecShareCBOR TxOut``: MemPack bytes (Babbage/TxOut.hs:526-541, Shelley/TxOut.hs:169-177).

    The CBOR ``TxOut`` alternative (pre-UTxO-HD snapshots) needs the wire decoder of
    m7.1.8, which is not on ``main``; it fails here until then.
    """
    t = d.peek_token_type()
    if t in (TokenType.BYTES, TokenType.BYTES_INDEF):
        return _dec_mem_pack(d, "TxOut", lambda raw: CompactTxOut.from_mempack(raw, era))
    raise NotImplementedError("m7.1.8-value-txout: CBOR-encoded TxOut inside UTxOState")


def dec_utxo_mempack(d: D, era: TxOutEra) -> UTxO:
    """``DecShareCBOR (UTxO era)``: ``decodeMap`` of ``TxIn`` to ``TxOut`` (UTxO.hs:120-128)."""
    return UTxO(decode_map(d, _dec_tx_in, lambda d: _dec_tx_out(d, era), key=_tx_in_ord))


def enc_utxo_mempack(e: Enc, utxo: UTxO) -> None:
    """``encodeMap encodeMemPack encodeMemPack . unUTxO`` (Types.hs:256-259)."""
    e.map_(
        utxo.un_utxo,
        lambda e, k: e.bytes_(pack_tx_in(k)),
        lambda e, v: e.bytes_(v.mempack()),
        key=_tx_in_ord,
    )


def enc_utxo_tables_mempack(e: Enc, tables: UTxOTables) -> None:
    """``enc_utxo_mempack`` of the stowed table, streamed in ``TxIn`` order.

    Haskell: ``toCBOR . stowLedgerTables`` (Ledger.hs:428-442, then Types.hs:256-259).
    """
    from vibe.cardano.consensus.ledger.tables import iter_tables

    e.map_ascending(
        tables.tables_size,
        iter_tables(tables),
        lambda e, k: e.bytes_(pack_tx_in(k)),
        lambda e, v: e.bytes_(v.mempack()),
    )


# ---------------------------------------------------------------------------
# The records
# ---------------------------------------------------------------------------


def _dec_utxo_state(d: D, ix: Interns, era: EraCodec) -> UTxOState:
    """``DecShareCBOR UTxOState`` (Types.hs:263-284)."""

    def body(d: D) -> UTxOState:
        utxo = dec_utxo_mempack(d, era.tx_out_era)
        deposited = dec_coin(d)
        fees = dec_coin(d)
        gov: Any
        if ix.store is not None and era.name == "Conway":
            # decision 1 (M7.4.4c): the completed DRep pulser's psDRepState goes to the store
            from vibe.cardano.ledger.state_store.snapshots import dec_gov_state_into_store

            gov = dec_gov_state_into_store(d, ix.store)
        else:
            _, raw = d.with_slice(lambda d: d.decode_term())
            gov = UndecodedGovState(_GOV_OWNER, raw)
        stake = era.dec_instant_stake(d, ix)
        return UTxOState(utxo, deposited, fees, gov, stake, dec_coin(d))

    return decode_record_named(d, "UTxOState", lambda _s: 6, body)


def _enc_utxo_state(e: Enc, s: UTxOState, era: EraCodec, tables: UTxOTables | None) -> None:
    """``EncCBOR UTxOState`` (Types.hs:248-261); the UTxO from ``tables`` when given."""
    e.list_len(6)
    if tables is None:
        enc_utxo_mempack(e, s.utxos_utxo)
    elif s.utxos_utxo.un_utxo:
        raise ValueError("encode with tables: the state's own UTxO must be empty (unstowed)")
    else:
        enc_utxo_tables_mempack(e, tables)
    enc_coin(e, s.utxos_deposited)
    enc_coin(e, s.utxos_fees)
    _enc_gov_state(e, s.utxos_gov_state)
    era.enc_instant_stake(e, s.utxos_instant_stake)
    enc_coin(e, s.utxos_donation)


def _enc_gov_state(e: Enc, g: Any) -> None:
    if isinstance(g, UndecodedTerm):
        enc_undecoded(e, g)
        return
    from vibe.cardano.ledger.state_store.snapshots import (
        StoredPulserGovState,
        enc_stored_gov_state,
    )

    if isinstance(g, StoredPulserGovState):
        enc_stored_gov_state(e, g)
        return
    from vibe.cardano.ledger.eras.conway.governance.state import (
        ConwayGovState,
        encode_conway_gov_state,
    )
    from vibe.cardano.ledger.eras.shelley.governance import ShelleyGovState

    if isinstance(g, ShelleyGovState):
        # A pre-Conway state an era translation built (m7.3.15).
        e.raw(g.to_cbor(e.version))
        return
    if isinstance(g, ConwayGovState):
        # The Babbage -> Conway translation's ``translateGovState`` result (m7.3.15).
        e.raw(encode_conway_gov_state(g))
        return
    raise NotImplementedError(f"{_GOV_OWNER}: GovState encoding of {type(g).__name__}")


def _dec_ledger_state(d: D, ix: Interns, era: EraCodec) -> LedgerState:
    """``DecShareCBOR LedgerState``: cert state, then UTxO state (Types.hs:512-530)."""

    def body(d: D) -> LedgerState:
        cert = era.dec_cert_state(d, ix)
        return LedgerState(_dec_utxo_state(d, ix, era), cert)

    return decode_record_named(d, "LedgerState", lambda _s: 2, body)


def _enc_ledger_state(e: Enc, s: LedgerState, era: EraCodec, tables: UTxOTables | None) -> None:
    e.list_len(2)
    era.enc_cert_state(e, s.ls_cert_state)
    _enc_utxo_state(e, s.ls_utxo_state, era, tables)


def _dec_epoch_state(d: D, ix: Interns, era: EraCodec) -> EpochState:
    """``DecCBOR EpochState`` (Types.hs:145-161)."""

    def body(d: D) -> EpochState:
        cas = dec_chain_account_state(d)
        ls = _dec_ledger_state(d, ix, era)
        snaps = dec_snap_shots(d, ix)
        return EpochState(cas, ls, snaps, dec_non_myopic(d, ix))

    return decode_record_named(d, "EpochState", lambda _s: 4, body)


def _enc_epoch_state(e: Enc, s: EpochState, era: EraCodec, tables: UTxOTables | None) -> None:
    """``EncCBOR EpochState`` (Types.hs:128-143)."""
    e.list_len(4)
    enc_chain_account_state(e, s.es_chain_account_state)
    _enc_ledger_state(e, s.es_l_state, era, tables)
    enc_snap_shots(e, s.es_snapshots)
    enc_non_myopic(e, s.es_non_myopic)


def dec_new_epoch_state(d: D, era: EraCodec, store: Any = None) -> NewEpochState:
    """``DecCBOR NewEpochState``: ``RecD NewEpochState`` of 7 fields (Types.hs:407-425).

    With a ``StateStore`` (decision A3, VNODE-18) the large maps and delegator sets are
    streamed into it, as one atomic fresh load (``StateStore.loading``); the record holds the
    store's views. The bytes accepted and rejected are the same either way.
    """
    ix = Interns(store)
    if store is not None:
        return store.loading(lambda: _dec_new_epoch_state(d, era, ix), fresh=True)
    return _dec_new_epoch_state(d, era, ix)


def _dec_new_epoch_state(d: D, era: EraCodec, ix: Interns) -> NewEpochState:
    def body(d: D) -> NewEpochState:
        epoch = d.decode_word64()
        bprev = dec_blocks_made(d)
        bcur = dec_blocks_made(d)
        es = _dec_epoch_state(d, ix, era)
        ru = decode_strict_maybe(d, lambda d: dec_pulsing_rew_update(d, ix))
        pd = dec_pool_distr(d, ix)
        if era.stashed_avvm == "null":
            d.decode_null()
            stashed: Any = None
        else:
            stashed = UndecodedTerm(
                "m7.1.8-value-txout", d.with_slice(lambda d: d.decode_term())[1]
            )
        return NewEpochState(epoch, bprev, bcur, es, ru, pd, stashed)

    return decode_record_named(d, "NewEpochState", lambda _s: 7, body)


def enc_new_epoch_state(
    e: Enc, nes: NewEpochState, era: EraCodec, tables: UTxOTables | None = None
) -> None:
    """``EncCBOR NewEpochState`` (Types.hs:388-405); ``nesRu`` is ``encodeStrictMaybe``
    of ``EncCBOR PulsingRewUpdate`` (RewardUpdate.hs:347-349) at ``e``'s version.

    With ``tables`` the ``utxosUtxo`` field is the table (the state's own must be
    empty): the bytes of the stowed state, without building it.
    """
    e.list_len(7)
    e.word(nes.nes_el)
    enc_blocks_made(e, nes.nes_bprev)
    enc_blocks_made(e, nes.nes_bcur)
    _enc_epoch_state(e, nes.nes_es, era, tables)
    e.strict_maybe(nes.nes_ru, enc_pulsing_rew_update)
    enc_pool_distr(e, nes.nes_pd)
    if era.stashed_avvm == "null":
        e.null()
    elif isinstance(nes.stashed_avvm_addresses, UTxO):
        # The Byron/Shelley translation's (m7.3.15): ``encCBOR (UTxO ShelleyEra)``,
        # whose ``TxOut`` CBOR is m7.1.8's; only the empty map is written here.
        if nes.stashed_avvm_addresses.un_utxo:
            raise NotImplementedError("m7.1.8-value-txout: CBOR of stashed AVVM TxOuts")
        e.map_len(0)
    else:
        enc_undecoded(e, nes.stashed_avvm_addresses)  # type: ignore[arg-type]


def decode_new_epoch_state(
    data: bytes | mmap.mmap, era: EraCodec = CONWAY, store: Any = None
) -> NewEpochState:
    """``decodeFull`` of a ``NewEpochState`` at the era's lowest protocol version.

    ``data``: the bytes, or a read-only ``mmap`` of a snapshot file, decoded in place
    (``state_store.load.mapped``).
    ``store``: load the large maps into this ``StateStore`` (see ``dec_new_epoch_state``);
    the load replaces the store only if the whole input decodes (trailing bytes
    included), atomically (``StateStore.loading``).
    """
    if store is None:
        return decode_full(
            era.version, "NewEpochState", lambda d: dec_new_epoch_state(d, era), data
        )
    return store.loading(
        lambda: decode_full(
            era.version, "NewEpochState", lambda d: dec_new_epoch_state(d, era, store), data
        ),
        fresh=True,
    )


def encode_new_epoch_state(
    nes: NewEpochState, era: EraCodec = CONWAY, tables: UTxOTables | None = None
) -> bytes:
    """``toEraCBOR``: the ``NewEpochState`` at the era's lowest protocol version.

    Pass the LedgerDB ``tables`` to write the stowed state (goldens, stowed
    snapshots); without them the state's own (normally empty) UTxO is written, which
    is the ``EmptyMK`` state a V2 snapshot's ``state`` file holds.
    """
    e = Enc(era.version)
    enc_new_epoch_state(e, nes, era, tables)
    return e.result()
