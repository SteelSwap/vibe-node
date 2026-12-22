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
equal the Haskell bytes. The consensus envelope around the ``NewEpochState`` (the HFC
telescope, ``encodeVersion``, the tip and transition fields, ``ExtLedgerState``) is
m7.3.14's: these tests step over it structurally and splice the re-encoded state back.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full, decode_list
from vibe.cardano.ledger.api import query_codec as q
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.credential import KeyHashObj
from vibe.cardano.ledger.core.state_codec import dec_chain_account_state, enc_chain_account_state
from vibe.cardano.ledger.core.tx_out import (
    CompactTxOut,
    MemPackError,
    TxOutEra,
    mk_tx_out,
    pack_tx_in,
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

if not CONSENSUS.is_dir() or not QUERIES.is_dir():
    pytest.skip("vendor submodules not checked out", allow_module_level=True)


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
    nes = nes_codec.decode_new_epoch_state(data[s:e], era)
    rebuilt = data[:s] + nes_codec.encode_new_epoch_state(nes, era) + data[e:]
    assert rebuilt == data


def _conway_nes():  # type: ignore[no-untyped-def]
    data = (CONSENSUS / "cardano/disk/LedgerState_Conway").read_bytes()
    s, e = _nes_in_hfc(data)
    return data[s:e], decode_new_epoch_state(data[s:e])


def test_conway_new_epoch_state_fields() -> None:
    """The decoded values are ``exampleNewEpochState``'s (Examples.hs:214-260)."""
    raw, nes = _conway_nes()
    assert encode_new_epoch_state(nes) == raw  # the contract entry points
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
    assert out.staking_credential() == KeyHashObj(
        bytes.fromhex("0d6a577e9441ad8ed9663931906e4d43ece8f82c712b1d0235affb06")  # type: ignore[arg-type]
    )


def test_tx_out_mem_pack_rejections() -> None:
    """``unpack`` failures: unknown tag, leftover bytes, short buffer (MemPack.hs:1477-1500).

    ``ShelleyTxOut`` has only tag 0 (Shelley/TxOut.hs:65-78); ``BabbageTxOut`` 0 to 5
    (Babbage/TxOut.hs:163-218).
    """
    _, nes = _conway_nes()
    [out] = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    good = out.mempack()
    for bad, era in [
        (good + b"\x00", TxOutEra.CONWAY),
        (good[:-1], TxOutEra.CONWAY),
        (b"\x06" + good[1:], TxOutEra.CONWAY),
        (b"\x01" + good[1:], TxOutEra.SHELLEY),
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
    e = Enc(11)
    e.list_(results, enc)
    assert e.result() == data


def test_utxo_state_accepts_cbor_tx_out() -> None:
    """``DecShareCBOR TxOut`` falls back to the CBOR ``TxOut`` when the entry is not bytes.

    Haskell: Babbage/TxOut.hs:526-541 (``decodeBabbageTxOut fromCborBackwardsBothAddr``),
    TxIn.hs:138-142. The golden's output written as a Babbage CBOR map
    ``{0: addr, 1: [100, {policy: {"couttsCoin": 1000}}]}`` decodes to the same state,
    which re-encodes (with MemPack) to the golden bytes. Vibe needs m7.1.8's CBOR
    ``TxOut`` decoder for this; strict-xfail until then.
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
