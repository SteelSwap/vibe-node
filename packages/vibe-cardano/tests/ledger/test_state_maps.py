"""``StateMap`` and the UTxO tables: the storage interfaces of decisions A2 and A3.

The interfaces must not change a single encoded byte: a ``StateMap`` encodes as the
``Map`` it stands for, and a ``NewEpochState`` encoded with its UTxO table equals the
stowed state encoded directly (``toCBOR . stowLedgerTables``,
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:428-442).
Sizes cross ``lengthThreshold`` (23), where ``encodeMap`` switches to indefinite length.
"""

from __future__ import annotations

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_map_ascending, encode_set
from vibe.cardano.consensus.ledger.tables import (
    InMemoryUTxOTables,
    iter_tables,
    stow_ledger_tables,
    unstow_ledger_tables,
)
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import (
    cred_ord,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateMap, StateSet
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.state_codec import enc_compact_coin, enc_credential
from vibe.cardano.ledger.core.tx_out import mk_tx_out, pack_tx_in
from vibe.cardano.ledger.eras.conway.state import (
    ConwayAccounts,
    ConwayAccountState,
    ConwayInstantStake,
)
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

from .test_ledger_state_golden import CONSENSUS, _nes_in_hfc


def _cred(rng: random.Random):  # type: ignore[no-untyped-def]
    h = rng.randbytes(28)
    return script_hash_obj(h) if rng.random() < 0.3 else key_hash_obj(h)


@settings(max_examples=30, deadline=None, derandomize=True)
@given(n=st.integers(0, 60), seed=st.integers(0, 2**16))
def test_state_map_encodes_as_map(n: int, seed: int) -> None:
    rng = random.Random(seed)
    plain = {_cred(rng): CompactCoin(rng.randrange(1, 2**40)) for _ in range(n)}
    sm = InMemoryStateMap(cred_ord, plain)
    assert isinstance(sm, StateMap) and sm == plain
    assert [k for k, _ in sm.ordered_items()] == sorted(plain, key=cred_ord)
    for version in (2, 9):
        a, b = Encoder(version), Encoder(version)
        encode_map(a, enc_credential, enc_compact_coin, plain, key=cred_ord)
        encode_map(b, enc_credential, enc_compact_coin, sm, key=cred_ord)
        assert a.result() == b.result()


def test_apply_delta_and_copy() -> None:
    rng = random.Random(7)
    c1, c2, c3 = (_cred(rng) for _ in range(3))
    sm = InMemoryStateMap(cred_ord, {c1: CompactCoin(1), c2: CompactCoin(2)})
    nxt = sm.copy()
    nxt.apply_delta({c1: None, c3: CompactCoin(3), _cred(rng): None})
    assert nxt == {c2: CompactCoin(2), c3: CompactCoin(3)}
    assert sm == {c1: CompactCoin(1), c2: CompactCoin(2)}  # the old version is untouched
    assert isinstance(nxt, InMemoryStateMap) and nxt.key_order is cred_ord


def test_records_wrap_mappings_and_update_purely() -> None:
    rng = random.Random(11)
    c1, c2 = _cred(rng), _cred(rng)
    st0 = ConwayAccountState(CompactCoin(0), CompactCoin(2), None, None)
    accounts = ConwayAccounts({c1: st0})
    assert isinstance(accounts.ca_states, StateMap)
    added = accounts.add_account_state(c2, st0)
    removed_state, removed = added.unregister_account(c1)
    assert removed_state == st0
    assert set(accounts.accounts_map) == {c1}
    assert set(added.accounts_map) == {c1, c2}
    assert set(removed.accounts_map) == {c2}
    assert isinstance(ConwayInstantStake({}).cis_credential_stake, StateMap)


def _tx_ins(rng: random.Random, n: int) -> list[TxIn]:
    return [TxIn(rng.randbytes(32), rng.randrange(3)) for _ in range(n)]  # type: ignore[arg-type]


@settings(max_examples=20, deadline=None, derandomize=True)
@given(n=st.integers(0, 80), chunk=st.integers(1, 9), seed=st.integers(0, 2**16))
def test_new_epoch_state_with_tables_is_stowed_bytes(n: int, chunk: int, seed: int) -> None:
    """Streaming the table gives the bytes of the stowed state, for any table size."""
    rng = random.Random(seed)
    data = (CONSENSUS / "cardano/disk/LedgerState_Conway").read_bytes()
    s, e = _nes_in_hfc(data)
    golden = nes_codec.decode_new_epoch_state(data[s:e], nes_codec.CONWAY)
    [out] = golden.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    utxo = {
        txin: mk_tx_out(out.compact_addr(), rng.randrange(1, 10**9)) for txin in _tx_ins(rng, n)
    }
    nes, _ = unstow_ledger_tables(golden)
    tables = InMemoryUTxOTables(utxo)
    assert [k for k, _ in iter_tables(tables, chunk)] == sorted(utxo)
    stowed = stow_ledger_tables(nes, tables)
    assert stowed.nes_es.es_l_state.ls_utxo_state.utxos_utxo == UTxO(utxo)
    expected = nes_codec.encode_new_epoch_state(stowed, nes_codec.CONWAY)
    assert nes_codec.encode_new_epoch_state(nes, nes_codec.CONWAY, tables) == expected


class _CountingMap(InMemoryStateMap):  # type: ignore[type-arg]
    """A stand-in store: counts versions and keeps its own type across ``copy``."""

    __slots__ = ()
    copies = 0

    def copy(self) -> _CountingMap:
        _CountingMap.copies += 1
        return _CountingMap(self.key_order, self)


def test_pure_updates_copy_once_and_keep_the_store() -> None:
    """``with_delta`` takes one version from the store and does not pull it into a ``dict``."""
    rng = random.Random(13)
    c1, c2 = _cred(rng), _cred(rng)
    st0 = ConwayAccountState(CompactCoin(0), CompactCoin(2), None, None)
    accounts = ConwayAccounts(_CountingMap(cred_ord, {c1: st0}))
    _CountingMap.copies = 0
    added = accounts.add_account_state(c2, st0)
    _, removed = added.unregister_account(c1)
    assert _CountingMap.copies == 2
    assert type(added.ca_states) is _CountingMap and type(removed.ca_states) is _CountingMap
    assert set(removed.accounts_map) == {c2}
    stake = ConwayInstantStake(_CountingMap(cred_ord, {}))
    _CountingMap.copies = 0
    assert type(stake.add_instant_stake(UTxO({})).cis_credential_stake) is _CountingMap
    assert _CountingMap.copies == 1


def test_map_uses_the_scan_only_for_its_own_order() -> None:
    """A ``StateMap`` kept in another order is still encoded in the requested ``Ord``."""
    rng = random.Random(17)
    plain = {_cred(rng): CompactCoin(i + 1) for i in range(30)}

    def reverse(c):  # type: ignore[no-untyped-def]
        tag, h = cred_ord(c)
        return (-tag, bytes(255 - b for b in h))

    a, b = Encoder(Version(9)), Encoder(Version(9))
    encode_map(a, enc_credential, enc_compact_coin, plain, key=cred_ord)
    encode_map(b, enc_credential, enc_compact_coin, InMemoryStateMap(reverse, plain), key=cred_ord)
    assert a.result() == b.result()


class _ScanOnlyMap(InMemoryStateMap):  # type: ignore[type-arg]
    """A stand-in store that may only be read by its ``ordered_items`` scan."""

    __slots__ = ()

    def items(self):  # type: ignore[no-untyped-def, override]
        raise AssertionError("the encoder collected the map instead of scanning it")


@pytest.mark.parametrize("version", [1, 2, 9, 12])
def test_map_streams_a_state_map_in_its_own_order(version: int) -> None:
    """``encode_map`` scans a ``StateMap`` kept in the requested ``Ord``; bytes as the sort."""
    rng = random.Random(31)
    plain = {_cred(rng): CompactCoin(i + 1) for i in range(30)}
    a, b = Encoder(Version(version)), Encoder(Version(version))
    encode_map(a, enc_credential, enc_compact_coin, plain, key=cred_ord)
    encode_map(b, enc_credential, enc_compact_coin, _ScanOnlyMap(cred_ord, plain), key=cred_ord)
    assert a.result() == b.result()


def test_map_ascending_checks_the_count() -> None:
    rng = random.Random(19)
    c = _cred(rng)
    with pytest.raises(ValueError, match="header says 2 entries, got 1"):
        encode_map_ascending(
            Encoder(Version(9)), enc_credential, enc_compact_coin, 2, iter([(c, CompactCoin(1))])
        )


class _ScanSet(StateSet):
    """A ``StateSet`` that scans in ``key_order`` and counts its scans (or yields too few)."""

    def __init__(self, order, xs, short: bool = False):  # type: ignore[no-untyped-def]
        self._order, self._xs, self._short, self.scans = order, frozenset(xs), short, 0

    @property
    def key_order(self):  # type: ignore[no-untyped-def]
        return self._order

    def ordered(self):  # type: ignore[no-untyped-def]
        self.scans += 1
        xs = sorted(self._xs, key=self._order)
        return iter(xs[1:] if self._short else xs)

    def with_delta(self, delta):  # type: ignore[no-untyped-def]
        raise NotImplementedError

    def __contains__(self, x: object) -> bool:
        return x in self._xs

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(self._xs)

    def __len__(self) -> int:
        return len(self._xs)


@pytest.mark.parametrize("version", [1, 2, 9, 12])
def test_set_streams_a_state_set_in_its_own_order(version: int) -> None:
    """``encode_set`` scans a ``StateSet`` kept in the requested ``Ord``; bytes as the sort."""
    rng = random.Random(23)
    xs = {_cred(rng) for _ in range(30)}
    s = _ScanSet(cred_ord, xs)
    a, b = Encoder(Version(version)), Encoder(Version(version))
    encode_set(a, enc_credential, frozenset(xs), key=cred_ord)
    encode_set(b, enc_credential, s, key=cred_ord)
    assert s.scans == 1 and a.result() == b.result()
    c = Encoder(Version(version))
    encode_set(c, enc_credential, s, key=lambda x: cred_ord(x))  # another key object: sorted
    assert s.scans == 1


def test_set_scan_checks_the_count() -> None:
    rng = random.Random(29)
    s = _ScanSet(cred_ord, {_cred(rng) for _ in range(3)}, short=True)
    with pytest.raises(ValueError, match="header says 3 elements, got 2"):
        encode_set(Encoder(Version(9)), enc_credential, s, key=cred_ord)


class _PackedOrderTables(InMemoryUTxOTables):
    """A backend that sorts by MemPack key bytes (``Word16`` index little-endian)."""

    def read_range(self, start, count):  # type: ignore[no-untyped-def, override]
        keys = sorted(self._m, key=pack_tx_in)
        i = 0 if start is None else keys.index(start) + 1
        chunk = keys[i : i + count]
        return {k: self._m[k] for k in chunk}, (chunk[-1] if chunk else None)


def test_tables_must_stream_in_ord_order() -> None:
    """Index 256 packs as ``00 01`` and sorts before index 1 (``01 00``) by bytes: rejected."""
    data = (CONSENSUS / "cardano/disk/LedgerState_Conway").read_bytes()
    s, e = _nes_in_hfc(data)
    nes, golden = unstow_ledger_tables(
        nes_codec.decode_new_epoch_state(data[s:e], nes_codec.CONWAY)
    )
    [out] = golden.read_range(None, 1)[0].values()
    tx_id = b"\x07" * 32
    utxo = {TxIn(tx_id, 1): out, TxIn(tx_id, 256): out}  # type: ignore[arg-type]
    assert nes_codec.encode_new_epoch_state(nes, nes_codec.CONWAY, InMemoryUTxOTables(utxo))
    with pytest.raises(ValueError, match="out of TxIn order"):
        nes_codec.encode_new_epoch_state(nes, nes_codec.CONWAY, _PackedOrderTables(utxo))
