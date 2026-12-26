"""Tests for Shelley witness and epoch boundary validation gaps.

These tests cover validation rules that were missing or under-tested in the
initial Shelley UTXO/UTXOW and delegation implementations:

1. Bootstrap (Byron) address witness handling
2. MissingScriptWitnessesUTxOW -- script-locked input without script witness
3. Extraneous script witnesses (Shelley allows them -- no rejection)
4. Epoch boundary crossing -- TTL spans an epoch boundary
12. Network ID in output address

Items 5-11 (delegation and pool-registration checks) ran against the strict
certificate path deleted in m7.4.10. POOL is now eras/shelley/rules/pool.py, tested
by tests/ledger/eras/shelley/test_pool_spec_imp.py and the ledger-oracle vectors
(tests/conformance/vectors/ledger/deleg-pool); the URL length (item 9) is a CDDL
decoder check, M7.1.9's.

Spec references:
    - Shelley ledger formal spec, Sections 9-10 (UTXO, UTXOW)
    - Shelley CDDL: ``url = tstr .size (0..64)``, ``pool_metadata_hash = $hash32``
    - ``cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Utxow.hs``
"""

from __future__ import annotations

import hashlib

from pycardano import (
    TransactionBody,
    TransactionInput,
    TransactionOutput,
)
from pycardano.address import Address
from pycardano.hash import (
    ScriptHash,
    TransactionId,
    VerificationKeyHash,
)
from pycardano.key import PaymentSigningKey, PaymentVerificationKey
from pycardano.nativescript import ScriptPubkey
from pycardano.network import Network
from pycardano.witness import TransactionWitnessSet, VerificationKeyWitness

from vibe.cardano.ledger.shelley import (
    ShelleyProtocolParams,
    validate_shelley_utxo,
    validate_shelley_witnesses,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fake_hash(prefix: int, size: int = 28) -> bytes:
    """Create a deterministic fake hash for testing."""
    return bytes([prefix] * size)


def _make_signing_key(seed: int = 0) -> PaymentSigningKey:
    """Create a deterministic signing key from a seed."""
    seed_bytes = seed.to_bytes(32, "big")
    return PaymentSigningKey(seed_bytes)


def _make_key_pair(seed: int = 0) -> tuple[PaymentSigningKey, PaymentVerificationKey]:
    """Create a deterministic signing/verification key pair."""
    sk = _make_signing_key(seed)
    vk = sk.to_verification_key()
    return sk, vk


def _make_address(vk: PaymentVerificationKey, network: Network = Network.TESTNET) -> Address:
    """Create a Shelley enterprise address from a verification key."""
    return Address(payment_part=vk.hash(), network=network)


def _make_tx_id(seed: int = 0) -> TransactionId:
    """Create a deterministic TransactionId from a seed."""
    digest = hashlib.blake2b(seed.to_bytes(4, "big"), digest_size=32).digest()
    return TransactionId(digest)


def _sign_tx_body(tx_body: TransactionBody, sk: PaymentSigningKey) -> VerificationKeyWitness:
    """Sign a transaction body and return a VKey witness."""
    tx_body_hash = tx_body.hash()
    signature = sk.sign(tx_body_hash)
    vk = sk.to_verification_key()
    return VerificationKeyWitness(vkey=vk, signature=signature)


def _make_script_address(script_hash_bytes: bytes, network: Network = Network.TESTNET) -> Address:
    """Create a Shelley script address (enterprise, script payment credential)."""
    return Address(payment_part=ScriptHash(script_hash_bytes), network=network)


# Test params: testnet (network_id=0) with small fees
TEST_PARAMS = ShelleyProtocolParams(
    min_fee_a=1,
    min_fee_b=100,
    max_tx_size=16384,
    min_utxo_value=1_000_000,
    key_deposit=2_000_000,
    pool_deposit=500_000_000,
    min_pool_cost=340_000_000,
    network_id=0,  # testnet
)


# ===========================================================================
# 1. Bootstrap (Byron) address witness
# ===========================================================================


class TestBootstrapAddressWitness:
    """Test that VKey witnesses work for spending from a regular Shelley address.

    In Shelley, Byron-era bootstrap addresses use a different witness format
    (bootstrap witnesses, key 2 in the witness set). Our current implementation
    does not yet support bootstrap witnesses -- it only handles VKey witnesses.
    This test documents the expected behavior: VKey witnesses for Shelley
    addresses work, and the bootstrap witness path is a known gap.

    Spec ref: Shelley formal spec, Section 10 (UTXOW)
    Haskell ref: ``bootstrapWitKeyHash`` in ``Cardano.Ledger.Shelley.Rules.Utxow``
    """

    def test_vkey_witness_for_shelley_address_succeeds(self):
        """A VKey witness that matches the payment key hash is accepted."""
        sk, vk = _make_key_pair(seed=42)
        addr = _make_address(vk, network=Network.TESTNET)
        tx_id = _make_tx_id(100)
        txin = TransactionInput(tx_id, 0)
        txout = TransactionOutput(addr, 5_000_000)
        utxo_set: dict[TransactionInput, TransactionOutput] = {txin: txout}

        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(addr, 3_000_000)],
            fee=2_000_000,
            ttl=1000,
        )
        wit = _sign_tx_body(tx_body, sk)
        witness_set = TransactionWitnessSet(vkey_witnesses=[wit])

        errors = validate_shelley_witnesses(tx_body, witness_set, utxo_set)
        assert errors == [], f"Expected no errors, got: {errors}"

    def test_bootstrap_address_without_bootstrap_witness_fails(self):
        """A Byron bootstrap address without a proper bootstrap witness should
        fail with a missing witness error since VKey witness won't match the
        bootstrap address format.

        This documents a known limitation -- our witness validation currently
        does not handle the bootstrap witness path (key 2 in witness set CDDL).
        """
        sk, vk = _make_key_pair(seed=42)

        # Create a fake "bootstrap-style" address by using a different key hash
        # so the VKey witness won't match
        other_sk, other_vk = _make_key_pair(seed=99)
        addr = _make_address(other_vk, network=Network.TESTNET)
        tx_id = _make_tx_id(101)
        txin = TransactionInput(tx_id, 0)
        txout = TransactionOutput(addr, 5_000_000)
        utxo_set: dict[TransactionInput, TransactionOutput] = {txin: txout}

        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(addr, 3_000_000)],
            fee=2_000_000,
            ttl=1000,
        )
        # Sign with the wrong key -- this simulates missing bootstrap witness
        wit = _sign_tx_body(tx_body, sk)
        witness_set = TransactionWitnessSet(vkey_witnesses=[wit])

        errors = validate_shelley_witnesses(tx_body, witness_set, utxo_set)
        assert any("MissingVKeyWitnessesUTxOW" in e for e in errors)


# ===========================================================================
# 2. MissingScriptWitnesses
# ===========================================================================


class TestMissingScriptWitnesses:
    """Test that spending from a script-locked UTxO without providing the
    script in the witness set is rejected.

    Spec ref: Shelley formal spec, Section 10 (UTXOW)
        scriptsNeeded txb utxo ⊆ dom (txscripts tx)
    Haskell ref: ``MissingScriptWitnessesUTxOW`` in
        ``Cardano.Ledger.Shelley.Rules.Utxow``
    """

    def test_script_locked_input_without_script_witness_rejected(self):
        """Input references a script-locked UTxO but no script in witness set."""
        script_hash_bytes = hashlib.blake2b(b"test_script", digest_size=28).digest()
        script_addr = _make_script_address(script_hash_bytes, Network.TESTNET)

        tx_id = _make_tx_id(200)
        txin = TransactionInput(tx_id, 0)
        txout = TransactionOutput(script_addr, 5_000_000)
        utxo_set: dict[TransactionInput, TransactionOutput] = {txin: txout}

        sk, vk = _make_key_pair(seed=1)
        dest_addr = _make_address(vk)
        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(dest_addr, 3_000_000)],
            fee=2_000_000,
            ttl=1000,
        )
        # No script in witness set -- only a VKey witness
        wit = _sign_tx_body(tx_body, sk)
        witness_set = TransactionWitnessSet(vkey_witnesses=[wit])

        errors = validate_shelley_witnesses(tx_body, witness_set, utxo_set)
        assert any("MissingScriptWitnessesUTxOW" in e for e in errors), (
            f"Expected MissingScriptWitnessesUTxOW, got: {errors}"
        )


# ===========================================================================
# 3. Extraneous script witnesses
# ===========================================================================


class TestExtraneousScriptWitnesses:
    """Test that including a native script in the witness set that no input
    references does NOT cause rejection in Shelley.

    In Shelley, the spec checks that scriptsNeeded ⊆ dom(txscripts), but does
    NOT require dom(txscripts) ⊆ scriptsNeeded. Extraneous scripts are
    tolerated. The Alonzo era later tightened this.

    Spec ref: Shelley formal spec, Section 10 (UTXOW)
    Haskell ref: Shelley does not have ``ExtraneousScriptWitnessesUTxOW``
        -- that failure was added in Alonzo.
    """

    def test_extraneous_script_in_witness_set_accepted(self):
        """Tx includes a native script that no input references -- still valid
        in Shelley.
        """
        sk, vk = _make_key_pair(seed=50)
        addr = _make_address(vk, network=Network.TESTNET)
        tx_id = _make_tx_id(300)
        txin = TransactionInput(tx_id, 0)
        txout = TransactionOutput(addr, 5_000_000)
        utxo_set: dict[TransactionInput, TransactionOutput] = {txin: txout}

        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(addr, 3_000_000)],
            fee=2_000_000,
            ttl=1000,
        )
        wit = _sign_tx_body(tx_body, sk)

        # Add an unreferenced native script (ScriptPubkey for some random key)
        unreferenced_script = ScriptPubkey(VerificationKeyHash(_fake_hash(0xFF)))

        witness_set = TransactionWitnessSet(
            vkey_witnesses=[wit],
            native_scripts=[unreferenced_script],
        )

        errors = validate_shelley_witnesses(tx_body, witness_set, utxo_set)
        # Shelley does NOT reject extraneous scripts
        assert errors == [], f"Shelley should accept extraneous scripts, got: {errors}"


# ===========================================================================
# 4. Epoch boundary crossing (TTL)
# ===========================================================================


class TestEpochBoundaryCrossing:
    """Test TTL behavior when a transaction's validity spans an epoch boundary.

    In Shelley, an epoch is 432000 slots (5 days at 1-second slots on mainnet).
    The TTL check is simply: current_slot < ttl. A tx with TTL in epoch N+1
    should be valid in epoch N but rejected once the slot passes.

    Spec ref: Shelley formal spec, Section 9 (ExpiredUTxO)
    Haskell ref: ``ExpiredUTxO`` in ``ShelleyUtxoPredFailure``
    """

    EPOCH_LENGTH = 432_000  # slots per epoch on mainnet

    def test_tx_valid_before_epoch_boundary(self):
        """Tx with TTL in the next epoch is valid in the current epoch."""
        sk, vk = _make_key_pair(seed=60)
        addr = _make_address(vk, network=Network.TESTNET)
        tx_id = _make_tx_id(400)
        txin = TransactionInput(tx_id, 0)
        utxo_set: dict[TransactionInput, TransactionOutput] = {
            txin: TransactionOutput(addr, 5_000_000)
        }

        # TTL is 100 slots into epoch 2 (epoch boundary at slot 432000)
        ttl = self.EPOCH_LENGTH + 100
        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(addr, 3_000_000)],
            fee=2_000_000,
            ttl=ttl,
        )

        # Current slot is in epoch 0 -- well before TTL
        current_slot = self.EPOCH_LENGTH - 1000
        errors = validate_shelley_utxo(tx_body, utxo_set, TEST_PARAMS, current_slot, tx_size=200)
        # Should not have ExpiredUTxO
        expired = [e for e in errors if "ExpiredUTxO" in e]
        assert expired == [], f"Tx should be valid before TTL, got: {expired}"

    def test_tx_rejected_after_ttl_in_next_epoch(self):
        """Tx with TTL in epoch N+1 is rejected when current slot >= TTL."""
        sk, vk = _make_key_pair(seed=60)
        addr = _make_address(vk, network=Network.TESTNET)
        tx_id = _make_tx_id(401)
        txin = TransactionInput(tx_id, 0)
        utxo_set: dict[TransactionInput, TransactionOutput] = {
            txin: TransactionOutput(addr, 5_000_000)
        }

        ttl = self.EPOCH_LENGTH + 100
        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(addr, 3_000_000)],
            fee=2_000_000,
            ttl=ttl,
        )

        # Current slot is past TTL
        current_slot = self.EPOCH_LENGTH + 100  # exactly at TTL (>= means expired)
        errors = validate_shelley_utxo(tx_body, utxo_set, TEST_PARAMS, current_slot, tx_size=200)
        expired = [e for e in errors if "ExpiredUTxO" in e]
        assert len(expired) == 1, f"Tx should be expired at TTL, got: {errors}"


# ===========================================================================
# 12. Network ID in output address
# ===========================================================================


class TestOutputAddressNetworkId:
    """Test that transaction outputs with addresses having the wrong network
    ID are rejected.

    Spec ref: Shelley formal spec, Section 9 (UTXO rule)
        ∀ txout ∈ txouts txb, netId txout_addr = NetworkId
    Haskell ref: ``WrongNetwork`` in ``ShelleyUtxoPredFailure``
    """

    def test_wrong_network_in_output_address_rejected(self):
        """Output address with mainnet network on a testnet chain is rejected."""
        sk, vk = _make_key_pair(seed=70)
        # Input is on testnet
        input_addr = _make_address(vk, network=Network.TESTNET)
        tx_id = _make_tx_id(500)
        txin = TransactionInput(tx_id, 0)
        utxo_set: dict[TransactionInput, TransactionOutput] = {
            txin: TransactionOutput(input_addr, 5_000_000)
        }

        # Output address is on MAINNET -- wrong for our testnet params
        output_addr = _make_address(vk, network=Network.MAINNET)
        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(output_addr, 3_000_000)],
            fee=2_000_000,
            ttl=1000,
        )

        errors = validate_shelley_utxo(
            tx_body, utxo_set, TEST_PARAMS, current_slot=500, tx_size=200
        )
        wrong_net = [e for e in errors if "WrongNetwork" in e]
        assert len(wrong_net) == 1, f"Expected WrongNetwork error, got: {errors}"

    def test_correct_network_in_output_address_accepted(self):
        """Output address with matching network ID is accepted."""
        sk, vk = _make_key_pair(seed=70)
        addr = _make_address(vk, network=Network.TESTNET)
        tx_id = _make_tx_id(501)
        txin = TransactionInput(tx_id, 0)
        utxo_set: dict[TransactionInput, TransactionOutput] = {
            txin: TransactionOutput(addr, 5_000_000)
        }

        tx_body = TransactionBody(
            inputs=[txin],
            outputs=[TransactionOutput(addr, 3_000_000)],
            fee=2_000_000,
            ttl=1000,
        )

        errors = validate_shelley_utxo(
            tx_body, utxo_set, TEST_PARAMS, current_slot=500, tx_size=200
        )
        wrong_net = [e for e in errors if "WrongNetwork" in e]
        assert wrong_net == [], f"Should accept matching network, got: {wrong_net}"
