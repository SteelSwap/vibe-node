"""Golden: ``NewEpochState`` and the ledger-state query results, byte for byte.

Every expected byte string is a golden file the Haskell repositories ship at the 11.2.4
pins, written by the Haskell encoders:

* ouroboros-consensus-cardano disk goldens ``cardano/disk/LedgerState_<Era>`` (Shelley
  to Conway), ``cardano/disk/ExtLedgerState_Conway`` and ``shelley/disk/LedgerState``.
  Their ``NewEpochState`` is cardano-ledger's ``exampleNewEpochState``
  (vendor/cardano-ledger/eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs:202-260);
  the Conway output value is ``exampleMultiAssetValue``
  (vendor/cardano-ledger/eras/mary/impl/testlib/Test/Cardano/Ledger/Mary/Examples.hs:88-96).
* cardano-ledger-api ``golden/conway/cbor/query*.cbor``: lists of query results encoded at
  Conway's ``eraProtVerHigh`` = 11 by ``cborGoldenSpec``
  (vendor/cardano-ledger/libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs:92-140).

Each test decodes with our decoder and re-encodes with our encoder; the result must
equal the Haskell bytes. The ``NewEpochState`` goldens are re-encoded the way vibe holds
the state (decision A2): the UTxO is unstowed into a table, the state keeps an empty
UTxO, and the encoder streams the table back into the ``utxosUtxo`` field. The consensus envelope around the ``NewEpochState`` (the HFC
telescope, ``encodeVersion``, the tip and transition fields, ``ExtLedgerState``) is
m7.3.14's: these tests step over it structurally and splice the re-encoded state back.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full, decode_list
from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, Version
from vibe.cardano.binary.encoder import Encoder, encode_list
from vibe.cardano.consensus.ledger.tables import (
    InMemoryUTxOTables,
    stow_ledger_tables,
    unstow_ledger_tables,
)
from vibe.cardano.ledger.api import query_codec as q
from vibe.cardano.ledger.core.credential import (
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    dec_chain_account_state,
    dec_leios_committee,
    dec_stake_pool_state,
    enc_chain_account_state,
    enc_leios_committee,
    enc_stake_pool_state,
)
from vibe.cardano.ledger.core.tx_out import (
    NO_DATUM,
    CompactTxOut,
    DatumHash,
    InlineDatum,
    MemPackError,
    NativeScript,
    PlutusScript,
    TxOutEra,
    mk_tx_out,
    pack_tx_in,
    unpack_tx_in,
)
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import (
    decode_new_epoch_state,
    encode_new_epoch_state,
)

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
CONSENSUS = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
QUERIES = REPO / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor"
BINARY = REPO / "vendor/cardano-ledger/libs/cardano-ledger-binary/golden"
PREVIEW_TX_OUTS = Path(__file__).parent / "golden/tx_out_mempack_preview.json"


# ---------------------------------------------------------------------------
# Stepping over the consensus envelope (m7.3.14 owns its codec)
# ---------------------------------------------------------------------------


def _term_span(d: VersionedDecoder) -> tuple[int, int]:
    start = d.offset()
    d.decode_term()
    return start, d.offset()


def _shelley_ledger_state(data: bytes, base: int) -> tuple[int, int]:
    """``encodeShelleyLedgerState``: ``[2, [tip, NewEpochState, transition]]``.

    vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:785-830.
    """
    d = VersionedDecoder(data[base:], 2)
    assert d.decode_list_len() == 2
    assert d.decode_word() == 2  # serialisationFormatVersion2
    assert d.decode_list_len() == 3
    d.decode_term()  # tip
    s, e = _term_span(d)
    return base + s, base + e


def _hfc_current(data: bytes, base: int) -> tuple[int, int]:
    """The current era's state in the HFC telescope: the last ``[bound, state]``."""
    d = VersionedDecoder(data[base:], 2)
    n = d.decode_list_len()
    for _ in range(n - 1):
        d.decode_term()  # past eras
    assert d.decode_list_len() == 2
    d.decode_term()  # start bound
    s, e = _term_span(d)
    return base + s, base + e


def _nes_in_hfc(data: bytes, base: int = 0) -> tuple[int, int]:
    s, _ = _hfc_current(data, base)
    return _shelley_ledger_state(data, s)


def _nes_in_ext(data: bytes) -> tuple[int, int]:
    """``ExtLedgerState``: ``[ledger, header state, peras state]``."""
    d = VersionedDecoder(data, 2)
    assert d.decode_list_len() == 3
    return _nes_in_hfc(data, d.offset())


DISK = [
    ("cardano/disk/LedgerState_Shelley", nes_codec.SHELLEY, _nes_in_hfc),
    ("cardano/disk/LedgerState_Allegra", nes_codec.ALLEGRA, _nes_in_hfc),
    ("cardano/disk/LedgerState_Mary", nes_codec.MARY, _nes_in_hfc),
    ("cardano/disk/LedgerState_Alonzo", nes_codec.ALONZO, _nes_in_hfc),
    ("cardano/disk/LedgerState_Babbage", nes_codec.BABBAGE, _nes_in_hfc),
    ("cardano/disk/LedgerState_Conway", nes_codec.CONWAY, _nes_in_hfc),
    ("cardano/disk/ExtLedgerState_Conway", nes_codec.CONWAY, _nes_in_ext),
    ("shelley/disk/LedgerState", nes_codec.SHELLEY, lambda b: _shelley_ledger_state(b, 0)),
]


@pytest.mark.parametrize(("name", "era", "locate"), DISK, ids=[d[0] for d in DISK])
def test_new_epoch_state_round_trip(
    name: str, era: nes_codec.EraCodec, locate: Callable[[bytes], tuple[int, int]]
) -> None:
    data = (CONSENSUS / name).read_bytes()
    s, e = locate(data)
    stowed = nes_codec.decode_new_epoch_state(data[s:e], era)
    assert data[:s] + nes_codec.encode_new_epoch_state(stowed, era) + data[e:] == data
    # A2: the in-memory state holds no UTxO; encoding streams it from the table.
    nes, tables = unstow_ledger_tables(stowed)
    assert len(nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo) == 0
    assert tables.tables_size == len(stowed.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo)
    rebuilt = data[:s] + nes_codec.encode_new_epoch_state(nes, era, tables) + data[e:]
    assert rebuilt == data
    assert stow_ledger_tables(nes, tables) == stowed
    # Without the table the UTxO field is the empty map (a V2 snapshot's state file).
    empty = nes_codec.decode_new_epoch_state(nes_codec.encode_new_epoch_state(nes, era), era)
    assert empty == nes
    with pytest.raises(ValueError, match="unstowed"):
        nes_codec.encode_new_epoch_state(stowed, era, tables)


def _conway_nes():  # type: ignore[no-untyped-def]
    data = (CONSENSUS / "cardano/disk/LedgerState_Conway").read_bytes()
    s, e = _nes_in_hfc(data)
    return data[s:e], decode_new_epoch_state(data[s:e])


def test_conway_new_epoch_state_fields() -> None:
    """The decoded values are ``exampleNewEpochState``'s (Examples.hs:214-260)."""
    raw, nes = _conway_nes()
    assert encode_new_epoch_state(nes) == raw  # the contract entry points
    unstowed, tables = unstow_ledger_tables(nes)
    assert encode_new_epoch_state(unstowed, tables) == raw
    assert nes.nes_el == 0
    assert dict(nes.nes_bprev.un_blocks_made) == {
        bytes.fromhex("e0a714319812c3f773ba04ec5d6b3ffcd5aad85006805b047b082541"): 10
    }
    es = nes.nes_es
    assert es.es_chain_account_state.cas_treasury.un_coin == 10000
    assert es.es_chain_account_state.cas_reserves.un_coin == 1000
    us = es.es_l_state.ls_utxo_state
    assert (us.utxos_deposited.un_coin, us.utxos_fees.un_coin, us.utxos_donation.un_coin) == (
        1000,
        1,
        0,
    )
    # emptySnapShots: every total defaults to 1, the derived distributions are empty.
    snaps = es.es_snapshots
    assert snaps.ss_stake_mark.ms_snap_shot.ss_total_active_stake.un_non_zero.un_coin == 1
    assert dict(snaps.ss_stake_set.ss_pool_distr.un_pool_distr) == {}
    assert nes.nes_pd.pd_total_active_stake.un_non_zero.un_coin == 1
    assert nes.stashed_avvm_addresses is None


DEVNET = REPO / "tests/conformance/vectors/ledger"
V2_SNAPSHOT = DEVNET / "devnet-conway/snapshot/1349_db-analyser"


def test_haskell_v2_snapshot_keeps_the_utxo_in_its_tables() -> None:
    """A2 against a real 11.2.4 LedgerDB V2 (InMemory) snapshot of the Conway devnet.

    * ``state`` (``[1, ExtLedgerState]``) holds the ``EmptyMK`` state: its
      ``NewEpochState`` has an empty UTxO and re-encodes byte for byte without tables.
    * ``tables`` is ``valuesMKEncoder``: ``[encodeMap encodeMemPack encodeMemPack]`` at
      Conway's ``eraProtVerLow`` (Tables.hs:276-282, Shelley Ledger.hs:372-373); the
      streaming table encoder writes the same bytes.
    * The oracle's ticked state at the next slot (``apply_tx.meta.json``, encoded by
      Haskell with the UTxO stowed) has exactly those entries in ``utxosUtxo`` and
      re-encodes byte for byte from its unstowed table.
    """
    state = (V2_SNAPSHOT / "state").read_bytes()
    d = VersionedDecoder(state, 2)
    assert (d.decode_list_len(), d.decode_word()) == (2, 1)
    s, e = _nes_in_ext(state[d.offset() :])
    s, e = s + d.offset(), e + d.offset()
    empty_mk = nes_codec.decode_new_epoch_state(state[s:e], nes_codec.CONWAY)
    assert len(empty_mk.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo) == 0
    assert nes_codec.encode_new_epoch_state(empty_mk, nes_codec.CONWAY) == state[s:e]

    meta = json.loads((DEVNET / "apply_tx.meta.json").read_text())
    stowed_raw = bytes.fromhex(meta["mempool_start"]["nes_cbor"])
    stowed = nes_codec.decode_new_epoch_state(stowed_raw, nes_codec.CONWAY)
    nes, tables = unstow_ledger_tables(stowed)
    assert tables.tables_size == 9
    assert nes_codec.encode_new_epoch_state(nes, nes_codec.CONWAY, tables) == stowed_raw

    e9 = Encoder(Version(9))
    e9.encode_list_len(1)
    nes_codec.enc_utxo_tables_mempack(e9, tables)
    assert e9.result() == (V2_SNAPSHOT / "tables").read_bytes()


def test_tx_out_mem_pack() -> None:
    """The UTxO entry is ``(TxIn (mkDummySafeHash 1) minBound, mkBasicTxOut addr value)``.

    ``mkTxOut`` picks ``TxOutCompact'`` for a multi-asset value (Babbage/TxOut.hs:436-472)
    and the value is ``MaryValue (Coin 100) {policy: {"couttsCoin": 1000}}``.
    """
    _, nes = _conway_nes()
    [(txin, out)] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.items()
    assert pack_tx_in(txin) == bytes.fromhex(
        "ee155ace9c40292074cb6aff8c9ccdd273c81648ff1149ef36bcea6ebb8a3e250000"
    )
    policy = bytes.fromhex("e0a714319812c3f773ba04ec5d6b3ffcd5aad85006805b047b082541")
    built = mk_tx_out(out.compact_addr(), 100, {policy: {b"couttsCoin": 1000}})
    assert built.mempack() == out.mempack()
    assert out.tag == 0 and out.coin() == 100
    assert out.staking_credential() == key_hash_obj(
        bytes.fromhex("0d6a577e9441ad8ed9663931906e4d43ece8f82c712b1d0235affb06")  # type: ignore[arg-type]
    )


def test_shelley_tx_out_mem_pack() -> None:
    """Shelley to Mary have only ``TxOutCompact`` (Shelley/TxOut.hs:139-145).

    The Shelley golden's output goes to a base address with an ada-only value, which
    from Alonzo on would be ``TxOut_AddrHash28_AdaOnly``; ``mk_tx_out`` at the Shelley
    era must keep tag 0 and ``CompactForm Coin``, as the Haskell bytes do.
    """
    data = (CONSENSUS / "cardano/disk/LedgerState_Shelley").read_bytes()
    s, e = _nes_in_hfc(data)
    nes = nes_codec.decode_new_epoch_state(data[s:e], nes_codec.SHELLEY)
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    built = mk_tx_out(out.compact_addr(), out.coin(), era=TxOutEra.SHELLEY)
    assert built.mempack() == out.mempack()
    assert mk_tx_out(out.compact_addr(), out.coin()).tag == 2  # the Conway form differs


def _preview_vectors() -> list[dict]:  # type: ignore[type-arg]
    return json.loads(PREVIEW_TX_OUTS.read_text())["vectors"]


def test_tx_out_mem_pack_preview() -> None:
    """Haskell-written MemPack ``TxIn``/``TxOut`` bytes from a preview LedgerDB tables file.

    One vector per constructor and address/datum/script shape (``golden/``'s ``source``
    says where they come from). Each output unpacks and re-packs to the same bytes, and
    ``mk_tx_out`` rebuilds it from its ``viewTxOut`` fields byte for byte: the
    ``AddrHash28`` encodings, the multi-asset rep of ``to`` (Mary/Value.hs:613-741) and
    the constructor choice of ``mkTxOut`` (Babbage/TxOut.hs:436-472).
    """
    for v in _preview_vectors():
        tx_in, raw = bytes.fromhex(v["tx_in"]), bytes.fromhex(v["tx_out"])
        assert pack_tx_in(unpack_tx_in(tx_in)) == tx_in, v["case"]
        out = CompactTxOut.from_mempack(raw, TxOutEra.CONWAY)
        assert out.mempack() == raw, v["case"]
        addr = bytes.fromhex(v["address"])
        assert (out.compact_addr(), out.coin()) == (addr, v["coin"]), v["case"]
        d = v["datum"]
        datum = (
            NO_DATUM
            if d is None
            else DatumHash(bytes.fromhex(d["hash"]))
            if "hash" in d
            else InlineDatum(bytes.fromhex(d["inline"]))
        )
        sc = v["script"]
        script = (
            None
            if sc is None
            else NativeScript(bytes.fromhex(sc["native"]))
            if "native" in sc
            else PlutusScript(sc["plutus"], bytes.fromhex(sc["bytes"]))
        )
        ma = {
            bytes.fromhex(pid): {bytes.fromhex(n): q for n, q in assets.items()}
            for pid, assets in v["multi_asset"].items()
        }
        assert mk_tx_out(addr, v["coin"], ma, datum, script).mempack() == raw, v["case"]
        # StakeRefBase only (Conway/State/Stake.hs:99-117): header types 0-3, bit 5 = script.
        expected = None
        if addr[0] >> 4 <= 3:
            h = addr[29:]
            expected = script_hash_obj(h) if addr[0] & 0x20 else key_hash_obj(h)  # type: ignore[arg-type]
        assert out.staking_credential() == expected, v["case"]


def test_leios_committee_golden() -> None:
    """``LeiosCommittee``: the list of ``[weight, [] / [vkey]]`` seats, as ``SetSnapShot`` stores it.

    cardano-ledger-binary's ``LeiosCommitteePV12``/``PV13`` goldens
    (vendor/cardano-ledger/libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/GoldenSpec.hs:40-60;
    codecs EncCBOR.hs:487-496, DecCBOR.hs:739-746).
    """
    for version in (12, 13):
        data = (BINARY / f"LeiosCommitteePV{version}.cbor").read_bytes()
        committee = decode_full(version, "LeiosCommittee", dec_leios_committee, data)
        e = Encoder(version)
        enc_leios_committee(e, committee)
        assert e.result() == data
        assert [s.seat_vkey is None for s in committee.leios_committee_seats] == [True, False]


def test_stake_pool_state_metadata_is_strict_maybe() -> None:
    """``StakePoolState``'s metadata is a plain ``StrictMaybe``: ``[]`` / ``[metadata]``.

    ``EncCBOR``/``DecCBOR StakePoolState`` write every field with ``To``/``From``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:220-266),
    so ``spsMetadata`` goes through ``encodeStrictMaybe``/``decodeStrictMaybe``
    (cardano-ledger-binary EncCBOR.hs:315-316, DecCBOR.hs:464-465), unlike
    ``StakePoolParams``' ``null`` form (StakePool.hs:722, 746). No Haskell golden holds
    a non-empty ``PState``, so the record is assembled from the Haskell
    ``queryPoolParameters`` golden's field bytes in the instance's order.
    """
    data = (QUERIES / "queryPoolParameters.cbor").read_bytes()
    d = VersionedDecoder(data, 9)
    assert d.decode_list_len() == 2
    d.decode_term()  # the empty first example
    d.decode_map_len()
    d.decode_term()  # pool id key
    assert d.decode_list_len() == 9
    fields = []
    for _ in range(9):
        s0 = d.offset()
        d.decode_term()
        fields.append(data[s0 : d.offset()])
    _pid, vrf, pledge, cost, margin, account, owners, relays, metadata = fields
    assert metadata[0] == 0x82  # SJust in the params' null form is the bare record
    assert account[:2] == b"\x58\x1d"  # header byte, then the staking hash
    script = account[2] & 0x10
    account_id = b"\x82" + (b"\x01" if script else b"\x00") + b"\x58\x1c" + account[3:]
    head = b"\x8b" + vrf + b"\x80" + pledge + cost + margin + account_id + owners + relays
    tail = b"\x00" + b"\xd9\x01\x02\x80"  # deposit 0, no delegators (tag 258 from v9)
    for md in (b"\x81" + metadata, b"\x80"):
        raw = head + md + tail
        sps = decode_full(9, "StakePoolState", lambda d: dec_stake_pool_state(d, Interns()), raw)
        e = Encoder(Version(9))
        enc_stake_pool_state(e, sps)
        assert e.result() == raw
    # The params' forms (bare record, ``null``) are not a ``StrictMaybe``.
    for md in (metadata, b"\xf6"):
        with pytest.raises(DecoderErrorDeserialiseFailure):
            decode_full(
                9, "StakePoolState", lambda d: dec_stake_pool_state(d, Interns()), head + md + tail
            )


def test_tx_out_mem_pack_rejections() -> None:
    """``unpack`` failures: unknown tag, leftover bytes, short buffer (MemPack.hs:1477-1500).

    ``ShelleyTxOut`` has only tag 0 (Shelley/TxOut.hs:65-78); ``BabbageTxOut`` 0 to 5
    (Babbage/TxOut.hs:163-218). A ``VarLen Word64`` takes at most 10 bytes and the first
    of 10 may carry only one value bit (``unpack7BitVarLenLast 0b_1111_1110``,
    MemPack.hs:1566-1576, 1636-1648). A native reference script is decoded when
    unpacked (``unpackMemoBytesM``, Allegra/Scripts.hs:277-280) and ``TimelockRaw`` has
    no tag 6 (Allegra/Scripts.hs:246-259).
    """
    _, nes = _conway_nes()
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    good = out.mempack()
    assert good[59:61] == b"\x01\x64"  # CompactValueMultiAsset, ada 100 as one VarLen byte
    native = bytes.fromhex(
        next(v for v in _preview_vectors() if v["case"] == "t5-addr7-datum0-script0")["tx_out"]
    )
    for bad, era in [
        (good + b"\x00", TxOutEra.CONWAY),
        (good[:-1], TxOutEra.CONWAY),
        (b"\x06" + good[1:], TxOutEra.CONWAY),
        (b"\x01" + good[1:], TxOutEra.SHELLEY),
        (good[:60] + b"\x82" + b"\x80" * 8 + b"\x00" + good[61:], TxOutEra.CONWAY),
        (good[:60] + b"\x80" * 10 + b"\x64" + good[61:], TxOutEra.CONWAY),
        (native.replace(b"\x82\x02\x82\x82\x04", b"\x82\x02\x82\x82\x06"), TxOutEra.CONWAY),
    ]:
        with pytest.raises(MemPackError):
            CompactTxOut.from_mempack(bad, era)


def test_new_epoch_state_record_length() -> None:
    """``RecD NewEpochState`` takes exactly 7 fields (Types.hs:407-425)."""
    raw, _ = _conway_nes()
    assert raw[0] == 0x87
    with pytest.raises(Exception, match="NewEpochState"):
        decode_new_epoch_state(b"\x86" + raw[1:])


def _qlist(dec):  # type: ignore[no-untyped-def]
    return lambda d: decode_list(d, dec)


QUERY = {
    "queryChainAccountState": (dec_chain_account_state, enc_chain_account_state),
    "queryAccountsDeposits": (q.dec_accounts_deposits, q.enc_accounts_deposits),
    "queryPoolState": (q.dec_query_pool_state_result, q.enc_query_pool_state_result),
    "queryPoolParameters": (q.dec_pool_parameters, q.enc_pool_parameters),
    "queryStakeSnapshots": (q.dec_stake_snapshots, q.enc_stake_snapshots),
    "queryDRepState": (q.dec_drep_state_map, q.enc_drep_state_map),
    "queryStakePoolDelegsAndRewards": (
        q.dec_stake_pool_delegs_and_rewards,
        q.enc_stake_pool_delegs_and_rewards,
    ),
}


@pytest.mark.parametrize("name", list(QUERY))
def test_query_result_round_trip(name: str) -> None:
    dec, enc = QUERY[name]
    data = (QUERIES / f"{name}.cbor").read_bytes()
    results = decode_full(11, name, _qlist(dec), data)
    e = Encoder(Version(11))
    encode_list(e, enc, results)
    assert e.result() == data


def test_utxo_state_accepts_cbor_tx_out() -> None:
    """``DecShareCBOR TxOut`` falls back to the CBOR ``TxOut`` when the entry is not bytes.

    Haskell: Babbage/TxOut.hs:526-541 (``decodeBabbageTxOut fromCborBackwardsBothAddr``),
    TxIn.hs:138-142. The golden's output written as a Babbage CBOR map
    ``{0: addr, 1: [100, {policy: {"couttsCoin": 1000}}]}`` decodes to the same state,
    which re-encodes (with MemPack) to the golden bytes (m7.1.8's CBOR ``TxOut``).
    """
    raw, nes = _conway_nes()
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    packed = out.mempack()
    policy = bytes.fromhex("e0a714319812c3f773ba04ec5d6b3ffcd5aad85006805b047b082541")
    addr = out.compact_addr()
    cbor_out = (
        b"\xa2\x00\x58\x39"
        + addr
        + b"\x01\x82\x18\x64\xa1\x58\x1c"
        + policy
        + b"\xa1\x4a"
        + b"couttsCoin"
        + b"\x19\x03\xe8"
    )
    mem_pack_entry = b"\x58" + bytes([len(packed)]) + packed
    assert raw.count(mem_pack_entry) == 1
    variant = raw.replace(mem_pack_entry, cbor_out)
    assert encode_new_epoch_state(decode_new_epoch_state(variant)) == raw


def _shelley_nes():  # type: ignore[no-untyped-def]
    data = (CONSENSUS / "cardano/disk/LedgerState_Shelley").read_bytes()
    s, e = _nes_in_hfc(data)
    return data[s:e], nes_codec.decode_new_epoch_state(data[s:e], nes_codec.SHELLEY)


def test_shelley_utxo_state_accepts_cbor_tx_out() -> None:
    """``DecShareCBOR ShelleyTxOut``: a non-bytes entry is ``decCBOR`` (Shelley/TxOut.hs:159-177).

    The golden's output written as ``[addr, coin]`` decodes to the same state. The coin
    is ``CompactForm Coin`` (``decodeWord64``, Coin.hs:193-194): a Mary-style value
    array is refused ("expected word").
    """
    raw, nes = _shelley_nes()
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    packed = out.mempack()
    addr = out.compact_addr()
    coin = out.coin()
    entry = b"\x58" + bytes([len(packed)]) + packed
    assert raw.count(entry) == 1
    head = b"\x82\x58" + bytes([len(addr)]) + addr
    word = Encoder(Version(2))
    word.encode_word(coin)
    variant = raw.replace(entry, head + word.result())
    assert (
        nes_codec.encode_new_epoch_state(
            nes_codec.decode_new_epoch_state(variant, nes_codec.SHELLEY), nes_codec.SHELLEY
        )
        == raw
    )
    with pytest.raises(DecoderErrorDeserialiseFailure, match="expected word"):
        nes_codec.decode_new_epoch_state(
            raw.replace(entry, head + b"\x82" + word.result() + b"\xa0"), nes_codec.SHELLEY
        )


def test_shelley_stashed_avvm_round_trips() -> None:
    """``StashedAVVMAddresses ShelleyEra = UTxO ShelleyEra`` (LedgerState/Types.hs:350-359).

    Decoded with ``decNoShareCBOR`` (the same entries as ``utxosUtxo``) and written
    with the derived ``Map TxIn ShelleyTxOut`` codec: ``{[txid, ix]: [addr, coin]}``.
    The golden's is empty; a one-entry stash round-trips through those bytes.
    """
    import dataclasses

    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

    raw, nes = _shelley_nes()
    assert nes.stashed_avvm_addresses == UTxO({})
    assert nes_codec.encode_new_epoch_state(nes, nes_codec.SHELLEY) == raw
    [(txin, out)] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.items()
    stashed = UTxO({txin: out})
    built = nes_codec.encode_new_epoch_state(
        dataclasses.replace(nes, stashed_avvm_addresses=stashed), nes_codec.SHELLEY
    )
    addr = out.compact_addr()
    word = Encoder(Version(2))
    word.encode_word(out.coin())
    expect = (
        b"\xa1\x82\x58\x20"
        + tx_in_id_bytes(txin)
        + bytes([txin.index])
        + b"\x82\x58"
        + bytes([len(addr)])
        + addr
        + word.result()
    )
    assert built.endswith(expect)
    back = nes_codec.decode_new_epoch_state(built, nes_codec.SHELLEY)
    assert back.stashed_avvm_addresses == stashed


def _conway_variant(cbor_out: bytes) -> bytes:
    raw, nes = _conway_nes()
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    packed = out.mempack()
    entry = b"\x58" + bytes([len(packed)]) + packed
    return raw.replace(entry, cbor_out)


def _conway_state_out(cbor_out: bytes) -> CompactTxOut:
    nes = decode_new_epoch_state(_conway_variant(cbor_out))
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    return out


def test_state_tx_out_address_is_read_backwards() -> None:
    """``decodeBabbageTxOut fromCborBackwardsBothAddr`` in the state (Babbage/TxOut.hs:534-541).

    At every version, unlike a transaction's ``fromCborBothAddr`` (Address.hs:459-503):
    bytes after the address are dropped, and a pointer whose slot is over 32 bits is
    read as it is; the compact bytes are the consumed prefix, not a re-serialisation.
    The same outputs in a Conway transaction body are refused (tx_out.oracle.jsonl
    rows ``addr_trailing_byte`` and ``addr_pointer_slot_2^33``).
    """
    from vibe.cardano.core_types import TxOut

    enterprise = b"\x60" + bytes(range(50, 78))
    trailing = b"\xa2\x00\x58\x1e" + enterprise + b"\x00\x01\x1a\x00\x1e\x84\x80"
    assert _conway_state_out(trailing).compact_addr() == enterprise
    pointer = b"\x40" + bytes(range(50, 78)) + b"\xa0\x80\x80\x80\x00\x00\x00"  # slot 2^33
    ptr_out = b"\xa2\x00\x58" + bytes([len(pointer)]) + pointer + b"\x01\x1a\x00\x1e\x84\x80"
    assert _conway_state_out(ptr_out).compact_addr() == pointer
    for out in (trailing, ptr_out):
        with pytest.raises(Exception):
            TxOut.from_cbor(out, protocol_version=9)
    # a reward-account header is no output address in the state either
    reward = b"\xa2\x00\x58\x1d\xe0" + bytes(range(50, 78)) + b"\x01\x1a\x00\x1e\x84\x80"
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _conway_state_out(reward)


def test_state_tx_out_refuses_what_the_wire_decoder_refuses() -> None:
    """Beyond the address the state's decoder is the wire one: a zero quantity at 9 is refused."""
    raw, nes = _conway_nes()
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    addr = out.compact_addr()
    policy = bytes(range(28))
    zero = b"\xa2\x00\x58\x39" + addr + b"\x01\x82\x18\x64\xa1\x58\x1c" + policy + b"\xa1\x41a\x00"
    with pytest.raises(DecoderErrorDeserialiseFailure, match="zeros"):
        decode_new_epoch_state(_conway_variant(zero))


_PRE_BABBAGE = {
    "Allegra": nes_codec.ALLEGRA,
    "Mary": nes_codec.MARY,
    "Alonzo": nes_codec.ALONZO,
}


def _pre_babbage_nes(era: str):  # type: ignore[no-untyped-def]
    data = (CONSENSUS / f"cardano/disk/LedgerState_{era}").read_bytes()
    s, e = _nes_in_hfc(data)
    codec = _PRE_BABBAGE[era]
    return data[s:e], codec, nes_codec.decode_new_epoch_state(data[s:e], codec)


def _wire_value(e: Encoder, coin: int, ma: dict[bytes, dict[bytes, int]]) -> None:
    """``encCBOR @MaryValue``: a coin, or ``[coin, multiasset]`` (Mary/Value.hs:354-362)."""
    if not ma:
        e.encode_word(coin)
        return
    e.encode_list_len(2)
    e.encode_word(coin)
    e.encode_map_len(len(ma))
    for pid, assets in ma.items():
        e.encode_bytes(pid)
        e.encode_map_len(len(assets))
        for name, n in assets.items():
            e.encode_bytes(name)
            e.encode_word(n)


def _wire_out(era: str, out: CompactTxOut, data_hash: bytes | None = None) -> bytes:
    """The golden's output as the era's CBOR ``TxOut``: ``[addr, value(, datum hash)]``."""
    e = Encoder(Version(int(_PRE_BABBAGE[era].version)))
    e.encode_list_len(2 if data_hash is None else 3)
    e.encode_bytes(out.compact_addr())
    _wire_value(e, *out.value(_PRE_BABBAGE[era].tx_out_era))
    if data_hash is not None:
        e.encode_bytes(data_hash)
    return e.result()


@pytest.mark.parametrize("era", sorted(_PRE_BABBAGE))
def test_pre_babbage_utxo_state_accepts_cbor_tx_out(era: str) -> None:
    """``decShareCBOR``: a non-bytes entry is the era's ``decCBOR`` (M7.1.15).

    ``ShelleyTxOut`` for Allegra and Mary (Shelley/TxOut.hs:159-177) and ``AlonzoTxOut``
    for Alonzo (Alonzo/TxOut.hs:390-426). Each golden (ouroboros-consensus
    ``LedgerState_<Era>``, one output; Mary's and Alonzo's hold a multi-asset value) has its
    MemPack entry written as the CBOR ``TxOut``: the state decodes to the same value and
    re-encodes (with MemPack) to the golden bytes.
    """
    raw, codec, nes = _pre_babbage_nes(era)
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    packed = out.mempack()
    entry = b"\x58" + bytes([len(packed)]) + packed
    assert raw.count(entry) == 1
    variant = raw.replace(entry, _wire_out(era, out))
    back = nes_codec.decode_new_epoch_state(variant, codec)
    assert back == nes
    assert nes_codec.encode_new_epoch_state(back, codec) == raw


def test_alonzo_utxo_state_cbor_tx_out_keeps_its_datum_hash() -> None:
    """Three items of ``DecCBOR (AlonzoTxOut era)`` keep the datum hash (Alonzo/TxOut.hs:390-412).

    ``Just 3`` is ``mkTxOutCompact`` with ``SJust`` the hash; the indefinite form reads
    the hash before the break. Mary's
    ``ShelleyTxOut`` has no third item (``decodeRecordNamed "ShelleyTxOut" (const 2)``).
    """
    raw, codec, nes = _pre_babbage_nes("Alonzo")
    [(txin, out)] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.items()
    packed = out.mempack()
    entry = b"\x58" + bytes([len(packed)]) + packed
    dh = bytes(range(32))
    with_dh = _wire_out("Alonzo", out, dh)
    got = nes_codec.decode_new_epoch_state(raw.replace(entry, with_dh), codec)
    [back] = got.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    assert back.data_hash() == dh
    assert back.value(TxOutEra.ALONZO) == out.value(TxOutEra.ALONZO)
    assert back.compact_addr() == out.compact_addr()
    indef = b"\x9f" + with_dh[1:] + b"\xff"
    again = nes_codec.decode_new_epoch_state(raw.replace(entry, indef), codec)
    assert again == got
    mary_raw, mary_codec, mary = _pre_babbage_nes("Mary")
    [mout] = mary.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    mpacked = mout.mempack()
    mentry = b"\x58" + bytes([len(mpacked)]) + mpacked
    with pytest.raises(DecoderErrorDeserialiseFailure):
        nes_codec.decode_new_epoch_state(
            mary_raw.replace(mentry, _wire_out("Mary", mout, dh)), mary_codec
        )


@pytest.mark.parametrize(
    ("era", "case"),
    [
        ("Allegra", "multi-asset value"),
        ("Mary", "datum hash"),
        ("Alonzo", "map form"),
        ("Alonzo", "four items"),
    ],
)
def test_pre_babbage_state_tx_out_refuses_what_the_era_refuses(era: str, case: str) -> None:
    """The era's ``decCBOR`` refuses what its transaction body refuses on key 1.

    Allegra's value is ``Coin`` (``decodeWord64``, "expected word"); Mary's
    ``ShelleyTxOut`` has two items; Alonzo's ``AlonzoTxOut`` is a 2- or 3-item array (no
    Babbage map form, "wrong number of terms" past three).
    """
    raw, codec, nes = _pre_babbage_nes(era)
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    packed = out.mempack()
    entry = b"\x58" + bytes([len(packed)]) + packed
    addr = out.compact_addr()
    head = b"\x58" + bytes([len(addr)]) + addr
    bad = {
        "multi-asset value": b"\x82" + head + b"\x82\x1a\x00\x0f\x42\x40\xa0",
        "datum hash": _wire_out(era, out, bytes(32)),
        "map form": b"\xa2\x00" + head + b"\x01\x1a\x00\x0f\x42\x40",
        "four items": b"\x84" + head + b"\x1a\x00\x0f\x42\x40\x58\x20" + bytes(32) + b"\x00",
    }[case]
    with pytest.raises(DecoderErrorDeserialiseFailure):
        nes_codec.decode_new_epoch_state(raw.replace(entry, bad), codec)


def test_utxo_tables_range_reads() -> None:
    """``read``/``read_range``/``tables_size`` as the InMemory backend answers them.

    ``readRange`` returns up to n entries strictly after the given key, in ``Ord``
    order, and the last key read (InMemory.hs:121-128).
    """
    _, nes = _conway_nes()
    [(txin, out)] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.items()
    entries = {txin: out}
    for i in (3, 1, 2):
        entries[type(txin)(bytes([i]) * 32, i)] = out  # type: ignore[arg-type]
    tables = InMemoryUTxOTables(entries)
    order = sorted(entries)
    assert tables.tables_size == 4
    assert tables.read([order[2], type(txin)(b"\x09" * 32, 0)]) == {order[2]: out}  # type: ignore[arg-type]
    page, last = tables.read_range(None, 3)
    assert list(page) == order[:3] and last == order[2]
    page, last = tables.read_range(last, 3)
    assert list(page) == order[3:] and last == order[3]
    assert tables.read_range(last, 3) == ({}, None)
