"""Tests for stake-credential extraction + incremental cred_stakes maintenance.

VNODE-416 Stage 2: keep ``node_kernel._cred_stakes`` current as new blocks
apply UTxO movements. Bootstrap (Mithril) seeds the map; this code keeps it
honest so the epoch-boundary recompute reflects current chain state instead
of a 56-epoch-stale snapshot.
"""

from __future__ import annotations

import pytest
from pycardano import Address

from vibe.cardano.ledger.stake_credential import (
    apply_utxo_deltas,
    extract_stake_credential,
)


# 28-byte test credentials
_PAY = b"\x11" * 28
_STAKE_A = b"\xaa" * 28
_STAKE_B = b"\xbb" * 28


def _make_base_address(payment: bytes, stake: bytes, testnet: bool = True) -> Address:
    """Build a Shelley base address with key-hash payment + key-hash stake."""
    # Header byte: type 0 (base, key-hash payment + key-hash stake) | network
    header = bytes([0x00 if not testnet else 0x00])  # type bits already 0
    network = 0x00 if testnet else 0x01
    raw = bytes([header[0] | network]) + payment + stake
    return Address.from_primitive(raw)


def _make_enterprise_address(payment: bytes, testnet: bool = True) -> Address:
    """Build a Shelley enterprise address (no stake part)."""
    network = 0x00 if testnet else 0x01
    raw = bytes([0x60 | network]) + payment  # type 6 = enterprise, key-hash payment
    return Address.from_primitive(raw)


class TestExtractStakeCredential:
    def test_base_address_returns_stake_hash(self) -> None:
        addr = _make_base_address(_PAY, _STAKE_A)
        assert extract_stake_credential(addr) == _STAKE_A

    def test_bech32_string_round_trip(self) -> None:
        addr = _make_base_address(_PAY, _STAKE_A)
        bech32 = str(addr)
        assert extract_stake_credential(bech32) == _STAKE_A

    def test_enterprise_returns_none(self) -> None:
        addr = _make_enterprise_address(_PAY)
        assert extract_stake_credential(addr) is None

    def test_none_input(self) -> None:
        assert extract_stake_credential(None) is None

    def test_empty_string(self) -> None:
        assert extract_stake_credential("") is None

    def test_malformed_string(self) -> None:
        assert extract_stake_credential("not-an-address") is None

    def test_raw_bytes_input(self) -> None:
        addr = _make_base_address(_PAY, _STAKE_A)
        assert extract_stake_credential(bytes(addr)) == _STAKE_A


class TestApplyUtxoDeltas:
    def test_credit_new_credential(self) -> None:
        m: dict[bytes, int] = {}
        apply_utxo_deltas(m, consumed=[], created=[(_STAKE_A, 100)])
        assert m == {_STAKE_A: 100}

    def test_increment_existing(self) -> None:
        m = {_STAKE_A: 50}
        apply_utxo_deltas(m, consumed=[], created=[(_STAKE_A, 20)])
        assert m == {_STAKE_A: 70}

    def test_debit_to_zero_removes_entry(self) -> None:
        m = {_STAKE_A: 30}
        apply_utxo_deltas(m, consumed=[(_STAKE_A, 30)], created=[])
        assert m == {}

    def test_partial_debit(self) -> None:
        m = {_STAKE_A: 100}
        apply_utxo_deltas(m, consumed=[(_STAKE_A, 40)], created=[])
        assert m == {_STAKE_A: 60}

    def test_none_credential_skipped(self) -> None:
        m = {_STAKE_A: 100}
        # An enterprise-address output has no stake credential -> None.
        # It must not corrupt the map.
        apply_utxo_deltas(m, consumed=[(None, 999)], created=[(None, 999)])
        assert m == {_STAKE_A: 100}

    def test_mixed_block(self) -> None:
        m = {_STAKE_A: 100, _STAKE_B: 50}
        apply_utxo_deltas(
            m,
            consumed=[(_STAKE_A, 10), (_STAKE_B, 10)],
            created=[(_STAKE_A, 30), (_STAKE_B, 5)],
        )
        assert m == {_STAKE_A: 120, _STAKE_B: 45}

    def test_consume_unknown_credential_no_crash(self) -> None:
        # If we somehow consume a UTxO whose credential isn't in cred_stakes
        # (e.g., bootstrap missed it), the map should not gain a negative entry.
        m: dict[bytes, int] = {}
        apply_utxo_deltas(m, consumed=[(_STAKE_A, 100)], created=[])
        assert m == {}
