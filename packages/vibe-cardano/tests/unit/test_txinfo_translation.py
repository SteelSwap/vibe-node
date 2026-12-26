"""TxInfo translation tests across Plutus versions and ledger eras.

The PlutusV3 cases of the legacy TxInfoBuilder (replaced by module 5.9b). The
V1/V2 cases are deleted: the V1/V2 translation is the ledger port of module 5.9a,
tested byte for byte against cardano-ledger's goldens in
``packages/vibe-cardano/tests/plutus/ledger/`` (among the deleted cases was one that
translated a Byron address to a ``PubKeyCredential``; Haskell refuses it with
``ByronTxOutInContext``).

Key behaviors under test:
    - V3 TxInfo includes deposit amounts in registration/deregistration certs
    - the validity interval's bounds
    - Field count: V3=16

Spec references:
    * Alonzo ledger formal spec, Section 4.3 (Script context)
    * Babbage ledger formal spec, Section 4.3 (PlutusV2 context)
    * Conway ledger formal spec (PlutusV3 context)
    * ``plutus-ledger-api/src/PlutusLedgerApi/V1/Contexts.hs``
    * ``plutus-ledger-api/src/PlutusLedgerApi/V2/Contexts.hs``
    * ``plutus-ledger-api/src/PlutusLedgerApi/V3/Contexts.hs``

Haskell references:
    * ``txInfoV1`` in ``Cardano.Ledger.Alonzo.Plutus.TxInfo``
    * ``txInfoV2`` in ``Cardano.Ledger.Babbage.Plutus.TxInfo``
    * ``txInfoV3`` in ``Cardano.Ledger.Conway.Plutus.TxInfo``
    * ``transAddr`` for Byron bootstrap address translation
"""

from __future__ import annotations

from vibe.cardano.core_types import (
    PlutusByteString,
    PlutusConstr,
    PlutusInteger,
    PlutusList,
)
from vibe.cardano.plutus.context import (
    TxInfoBuilder,
    interval_to_data,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _base_address(payment_hash: bytes, staking_hash: bytes) -> bytes:
    """Build a type-0 base address (key payment, key staking)."""
    return bytes([0x00]) + payment_hash + staking_hash


def _enterprise_address(payment_hash: bytes) -> bytes:
    """Build a type-6 enterprise address (key payment, no staking)."""
    return bytes([0x60]) + payment_hash


def _script_address(script_hash: bytes, staking_hash: bytes) -> bytes:
    """Build a type-1 base address (script payment, key staking)."""
    return bytes([0x10]) + script_hash + staking_hash


def _byron_bootstrap_address() -> bytes:
    """Build a mock Byron bootstrap address.

    Byron addresses have header type 0x82 (bit pattern 1000xxxx).
    They use a different internal structure (CBOR-encoded with root hash),
    but for Plutus translation the key insight is: the address bytes are
    shorter than 29 bytes (no standard 28-byte payment hash after header),
    triggering the bootstrap path in address_to_data.

    Haskell ref: ``transAddr`` in ``Cardano.Ledger.Alonzo.Plutus.TxInfo``
    translates BootstrapAddress by hashing the address to get a 28-byte
    PubKeyCredential.
    """
    # Byron bootstrap: header 0x82, followed by a CBOR payload.
    # We simulate with header + 20 bytes (shorter than the 28+1 needed
    # for Shelley-style parsing, so it hits the bootstrap branch).
    return bytes([0x82]) + b"\xab" * 20


def _byron_address_with_known_hash() -> tuple[bytes, bytes]:
    """Build a Byron bootstrap address and its expected PubKeyCredential hash.

    In the Haskell node, Byron addresses are translated by extracting the
    address root or hashing the serialized address to produce a 28-byte
    credential. Our address_to_data takes the raw bytes after the header.

    Returns (address_bytes, expected_credential_bytes).
    """
    addr = _byron_bootstrap_address()
    # Our implementation extracts addr[1:] when len < 29
    expected_cred = addr[1:]
    return addr, expected_cred


# ---------------------------------------------------------------------------
# Test 1: Alonzo TxInfo with Byron address in output
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Test 3-6: Babbage TxInfo V2 features
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Test 7-8: Conway TxInfo V3 certificate deposits
# ---------------------------------------------------------------------------


class TestConwayTxInfoV3Certs:
    """Conway V3 TxInfo includes deposit amounts in certificate info.

    In PlutusV3, the TxCert type replaces DCert and includes explicit
    deposit amounts for registration and deregistration, unlike V1/V2
    which had no deposit information in the certificate.

    Spec ref: Conway ledger formal spec, TxCert definition.
    Haskell ref: ``TxCert`` in ``PlutusLedgerApi.V3.Contexts``

    V3 TxCert constructors (relevant subset):
        TxCertRegStaking = Constr 0 [Credential, Maybe Lovelace]
        TxCertUnRegStaking = Constr 1 [Credential, Maybe Lovelace]
        TxCertDelegStaking = Constr 2 [Credential, Delegatee]
        ...
    """

    def _make_reg_cert_v3(self, credential: PlutusConstr, deposit: int) -> PlutusConstr:
        """Build a V3 TxCertRegStaking with deposit.

        TxCertRegStaking = Constr 0 [Credential, Maybe Lovelace]
        """
        # Just deposit
        maybe_deposit = PlutusConstr(0, [PlutusInteger(deposit)])
        return PlutusConstr(0, [credential, maybe_deposit])

    def _make_dereg_cert_v3(self, credential: PlutusConstr, refund: int) -> PlutusConstr:
        """Build a V3 TxCertUnRegStaking with deposit refund.

        TxCertUnRegStaking = Constr 1 [Credential, Maybe Lovelace]
        """
        maybe_refund = PlutusConstr(0, [PlutusInteger(refund)])
        return PlutusConstr(1, [credential, maybe_refund])

    def _make_reg_cert_v1(self, credential: PlutusConstr) -> PlutusConstr:
        """Build a V1/V2 DCertDelegRegKey (no deposit info).

        DCertDelegRegKey = Constr 0 [StakingCredential]
        """
        return PlutusConstr(0, [credential])

    def test_registration_cert_includes_deposit(self) -> None:
        """V3 registration cert should carry the deposit amount.

        In Conway, the protocol tracks deposits explicitly. The V3 TxCert
        for registration includes Maybe Lovelace deposit. This is new --
        V1/V2 DCert has no deposit field.

        Haskell ref: ``TxCertRegStaking`` in ``PlutusLedgerApi.V3.Contexts``
        """
        stake_cred = PlutusConstr(0, [PlutusByteString(b"\x11" * 28)])
        deposit_lovelace = 2_000_000  # Standard key deposit

        reg_cert = self._make_reg_cert_v3(stake_cred, deposit_lovelace)

        builder = TxInfoBuilder()
        builder.dcerts.append(reg_cert)
        builder.set_tx_id(b"\xaa" * 32)

        tx_info = builder.build_v3()

        # V3 field index 5 = dcerts (same position as V1/V2)
        dcerts = tx_info.fields[5]
        assert isinstance(dcerts, PlutusList)
        assert len(dcerts.value) == 1

        cert = dcerts.value[0]
        assert isinstance(cert, PlutusConstr)
        # TxCertRegStaking = Constr 0
        assert cert.constructor == 0

        # Second field is Maybe Lovelace (deposit)
        maybe_deposit = cert.fields[1]
        assert maybe_deposit.constructor == 0, "Deposit should be Just"
        assert maybe_deposit.fields[0] == PlutusInteger(deposit_lovelace)

    def test_deregistration_cert_includes_refund(self) -> None:
        """V3 deregistration cert should carry the deposit refund amount.

        Haskell ref: ``TxCertUnRegStaking`` in ``PlutusLedgerApi.V3.Contexts``
        """
        stake_cred = PlutusConstr(0, [PlutusByteString(b"\x22" * 28)])
        refund_lovelace = 2_000_000

        dereg_cert = self._make_dereg_cert_v3(stake_cred, refund_lovelace)

        builder = TxInfoBuilder()
        builder.dcerts.append(dereg_cert)
        builder.set_tx_id(b"\xaa" * 32)

        tx_info = builder.build_v3()

        dcerts = tx_info.fields[5]
        cert = dcerts.value[0]

        # TxCertUnRegStaking = Constr 1
        assert cert.constructor == 1

        # Second field is Maybe Lovelace (refund)
        maybe_refund = cert.fields[1]
        assert maybe_refund.constructor == 0, "Refund should be Just"
        assert maybe_refund.fields[0] == PlutusInteger(refund_lovelace)


# ---------------------------------------------------------------------------
# Test 9: Conway PV9+ validity interval open upper bound
# ---------------------------------------------------------------------------


class TestValidityIntervalPV9:
    """PV9+ changes V1 TxInfo translation to use open (exclusive) upper bound.

    Before PV9, the Haskell node translated the validity interval for V1
    TxInfo with a closed (inclusive) upper bound. Starting with PV9 (Conway),
    even V1 TxInfo translation uses an open (exclusive) upper bound to match
    the mathematical convention.

    Spec ref: Conway ledger formal spec, Section on time translation.
    Haskell ref: ``transVITime`` in ``Cardano.Ledger.Alonzo.Plutus.TxInfo``
        changed to always use open upper bound in PV9+.

    Our interval_to_data uses:
        - Upper bound Finite: closure = Constr 0 [] = False (exclusive/open)
        - Lower bound Finite: closure = Constr 1 [] = True (inclusive)
    This matches the PV9+ behavior.
    """

    def test_upper_bound_is_open_exclusive(self) -> None:
        """Finite upper bound should be exclusive (open) -- Closure = False.

        Interval = Constr 0 [LowerBound, UpperBound]
        UpperBound = Constr 0 [Extended, Closure]
        Closure: Constr 0 [] = False, Constr 1 [] = True

        PV9+ convention: upper bound is always exclusive (False).
        """
        interval = interval_to_data(lower_bound=1000, upper_bound=2000)

        upper_bound = interval.fields[1]  # UpperBound
        closure = upper_bound.fields[1]  # Closure

        # False = Constr 0 []
        assert closure.constructor == 0, (
            "Upper bound closure should be False (Constr 0 = exclusive/open), "
            f"got Constr {closure.constructor}"
        )
        assert len(closure.fields) == 0

    def test_lower_bound_is_closed_inclusive(self) -> None:
        """Finite lower bound should be inclusive (closed) -- Closure = True.

        Lower bound convention is always inclusive.
        """
        interval = interval_to_data(lower_bound=1000, upper_bound=2000)

        lower_bound = interval.fields[0]  # LowerBound
        closure = lower_bound.fields[1]  # Closure

        # True = Constr 1 []
        assert closure.constructor == 1, (
            "Lower bound closure should be True (Constr 1 = inclusive/closed), "
            f"got Constr {closure.constructor}"
        )


# ---------------------------------------------------------------------------
# Test 10: Field count invariants across versions
# ---------------------------------------------------------------------------


class TestTxInfoFieldCounts:
    """TxInfo field counts must exactly match the Plutus ledger API per version.

    This is a critical structural invariant. If the field count is wrong,
    Plutus scripts will crash or produce incorrect results because they
    destructure TxInfo by position.

    Haskell ref:
        V1 TxInfo: 10 fields (PlutusLedgerApi.V1.Contexts)
        V2 TxInfo: 12 fields (PlutusLedgerApi.V2.Contexts)
        V3 TxInfo: 16 fields (PlutusLedgerApi.V3.Contexts)
    """

    def test_v3_txinfo_has_16_fields(self) -> None:
        """PlutusV3 TxInfo: adds voting_procedures, proposal_procedures,
        current_treasury_amount, treasury_donation = 16 fields.
        """
        builder = TxInfoBuilder()
        builder.set_tx_id(b"\xaa" * 32)
        tx_info = builder.build_v3()
        assert len(tx_info.fields) == 16, (
            f"V3 TxInfo must have 16 fields, got {len(tx_info.fields)}"
        )
