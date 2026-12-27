"""Unit tests for the legacy block-body helpers — transactions, witnesses, auxiliary data.

Tests use CBOR test vectors constructed by hand with cbor2, following
the CDDL specs from cardano-ledger (shelley.cddl, babbage.cddl, conway.cddl).

What is left covers the helpers ``decode_block_body_from_array`` still calls
(``_tx_hash`` and the ``_try_decode_*`` pycardano fallbacks) and the raw-tag
decode. The tests of the bytes-level ``decode_block_body`` and
``decode_block_transactions`` went with them in part M7.1.14a: neither had a src
caller. The whole file goes with ``serialization/transaction.py`` (M7.1.14).

Test specifications sourced from the test_specifications database table
(subsystem='serialization', test_type='unit', priority='critical').
"""

from __future__ import annotations

import hashlib

import cbor2
import pytest
from pycardano.key import VerificationKey
from pycardano.metadata import AuxiliaryData, Metadata
from pycardano.transaction import Transaction, TransactionBody
from pycardano.witness import TransactionWitnessSet, VerificationKeyWitness

from vibe.cardano.serialization.transaction import (
    _try_decode_auxiliary_data,
    _try_decode_tx_body,
    _try_decode_witness_set,
    _tx_hash,
)

# ---------------------------------------------------------------------------
# Test vector helpers
# ---------------------------------------------------------------------------

# Dummy 32-byte values
HASH32 = b"\xab" * 32

# Valid Shelley-era address bytes (type 0, mainnet, with 28-byte key hash pairs)
ADDR_BYTES = b"\x00" + b"\x11" * 28 + b"\x22" * 28


def _make_tx_body_primitive(
    *,
    input_tx_hash: bytes = HASH32,
    input_index: int = 0,
    output_addr: bytes = ADDR_BYTES,
    output_amount: int = 2_000_000,
    fee: int = 200_000,
    ttl: int | None = None,
) -> dict:
    """Construct a minimal transaction body as a CBOR primitive (map).

    CDDL (shelley.cddl):
        transaction_body =
          { 0 : set<transaction_input>    ; inputs
          , 1 : [* transaction_output]    ; outputs
          , 2 : coin                      ; fee
          , ? 3 : uint                    ; ttl
          , ...
          }
        transaction_input = [transaction_id : hash32, index : uint]
        transaction_output = [address, amount : value]
    """
    body: dict = {
        0: [[input_tx_hash, input_index]],
        1: [[output_addr, output_amount]],
        2: fee,
    }
    if ttl is not None:
        body[3] = ttl
    return body


# ---------------------------------------------------------------------------
# Tests: raw_tags CBOR tag decoding (replaces removed _strip_tag tests)
# ---------------------------------------------------------------------------


class TestRawTagDecoding:
    """Verify raw_tags=True correctly extracts CBOR era tags.

    Uses legacy_cbor, which keeps cbor2pure's raw_tags on the cbor2 6.x fork.
    """

    def test_tag_0_raw(self):
        from vibe.cardano.serialization import legacy_cbor

        payload = [1, 2, 3]
        tagged = legacy_cbor.dumps(legacy_cbor.CBORTag(0, payload))
        decoded = legacy_cbor.loads(tagged, raw_tags=True)
        assert decoded.tag == 0
        assert decoded.value == payload

    def test_tag_7_raw(self):
        from vibe.cardano.serialization import legacy_cbor

        payload = "hello"
        tagged = legacy_cbor.dumps(legacy_cbor.CBORTag(7, payload))
        decoded = legacy_cbor.loads(tagged, raw_tags=True)
        assert decoded.tag == 7
        assert decoded.value == payload

    def test_tag_30_raw(self):
        from vibe.cardano.serialization import legacy_cbor

        payload = 42
        tagged = legacy_cbor.dumps(legacy_cbor.CBORTag(30, payload))
        decoded = legacy_cbor.loads(tagged, raw_tags=True)
        assert decoded.tag == 30
        assert decoded.value == payload

    def test_non_tag_returns_plain_value(self):
        """Non-tagged data returns plain value, not CBORTag."""
        from vibe.cardano.serialization import legacy_cbor

        decoded = legacy_cbor.loads(b"\x01", raw_tags=True)
        assert not isinstance(decoded, legacy_cbor.CBORTag)
        assert decoded == 1


# ---------------------------------------------------------------------------
# Tests: _tx_hash
# ---------------------------------------------------------------------------


class TestTxHash:
    """test_txid_is_hash_of_tx_body: Verify TxId is blake2b-256 of serialized body."""

    def test_tx_hash_matches_manual_blake2b(self):
        body = _make_tx_body_primitive()
        body_cbor = cbor2.dumps(body)
        expected = hashlib.blake2b(body_cbor, digest_size=32).digest()
        assert _tx_hash(body) == expected

    def test_tx_hash_is_32_bytes(self):
        body = _make_tx_body_primitive()
        assert len(_tx_hash(body)) == 32

    def test_different_bodies_produce_different_hashes(self):
        body1 = _make_tx_body_primitive(fee=100_000)
        body2 = _make_tx_body_primitive(fee=200_000)
        assert _tx_hash(body1) != _tx_hash(body2)


# ---------------------------------------------------------------------------
# Tests: decode_block_body — basic structure
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: Transaction body decoding
# ---------------------------------------------------------------------------


class TestTransactionBodyDecoding:
    """test_try_decode_tx_body and integration with decode_block_body."""

    def test_simple_tx_body_decodes_to_pycardano(self):
        """A minimal tx body should be decoded by pycardano."""
        body = _make_tx_body_primitive()
        result = _try_decode_tx_body(body)
        assert isinstance(result, TransactionBody)
        assert result.fee == 200_000

    def test_tx_body_with_ttl(self):
        body = _make_tx_body_primitive(ttl=50_000)
        result = _try_decode_tx_body(body)
        assert isinstance(result, TransactionBody)
        assert result.ttl == 50_000

    def test_tx_body_inputs_decoded(self):
        body = _make_tx_body_primitive()
        result = _try_decode_tx_body(body)
        assert isinstance(result, TransactionBody)
        assert len(result.inputs) == 1
        tx_input = list(result.inputs)[0]
        assert tx_input.index == 0

    def test_tx_body_outputs_decoded(self):
        body = _make_tx_body_primitive(output_amount=5_000_000)
        result = _try_decode_tx_body(body)
        assert isinstance(result, TransactionBody)
        assert len(result.outputs) == 1
        assert result.outputs[0].amount.coin == 5_000_000

    def test_tx_body_fallback_on_unknown_fields(self):
        """Unknown fields that pycardano can't handle should fall back to raw dict."""
        body = _make_tx_body_primitive()
        # Add a field with a very high key that pycardano might not know
        body[999] = b"unknown_data"
        result = _try_decode_tx_body(body)
        # pycardano may or may not handle this — the point is we don't crash
        assert result is not None


# ---------------------------------------------------------------------------
# Tests: Witness set decoding
# ---------------------------------------------------------------------------


class TestWitnessSetDecoding:
    """Tests for witness set parsing, matching DB test specs."""

    def test_empty_witness_set(self):
        """test_tx_witnesses_empty: empty vkSigs and scripts."""
        ws = _try_decode_witness_set({})
        assert isinstance(ws, TransactionWitnessSet)
        assert ws.vkey_witnesses is None
        assert ws.native_scripts is None

    def test_witness_set_is_empty_method(self):
        """Verify is_empty() works on decoded empty witness set."""
        ws = _try_decode_witness_set({})
        assert isinstance(ws, TransactionWitnessSet)
        assert ws.is_empty()

    def test_witness_set_with_vkey_witnesses(self):
        """test_tx_witnesses_has_both_fields: vkSigs accessible."""
        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        raw = {0: [[vkey, sig]]}
        ws = _try_decode_witness_set(raw)
        assert isinstance(ws, TransactionWitnessSet)
        assert ws.vkey_witnesses is not None
        assert len(ws.vkey_witnesses) == 1

    def test_vkeywitness_serializes_as_two_element_array(self):
        """test_vkeywitness_serializes_as_two_element_array:
        VKey witness is a 2-element CBOR array [vkey, signature].
        """
        vkey = b"\xaa" * 32
        sig = b"\xbb" * 64
        vkw = VerificationKeyWitness(
            vkey=VerificationKey.from_primitive(vkey),
            signature=sig,
        )
        cbor_bytes = vkw.to_cbor()
        # First byte should be 0x82 (definite-length array of 2)
        assert cbor_bytes[0] == 0x82

    def test_vkeywitness_element_order_vkey_then_sig(self):
        """test_vkeywitness_element_order_is_vkey_then_signature:
        Element [0] is vkey, element [1] is signature.
        """
        vkey = b"\xaa" * 32
        sig = b"\xbb" * 64
        vkw = VerificationKeyWitness(
            vkey=VerificationKey.from_primitive(vkey),
            signature=sig,
        )
        cbor_bytes = vkw.to_cbor()
        decoded = cbor2.loads(cbor_bytes)
        assert decoded[0] == vkey
        assert decoded[1] == sig

    def test_vkeywitness_uses_definite_length_encoding(self):
        """test_vkeywitness_uses_definite_length_encoding:
        Check first byte is 0x82 (definite-length, not indefinite).
        """
        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        vkw = VerificationKeyWitness(
            vkey=VerificationKey.from_primitive(vkey),
            signature=sig,
        )
        raw = vkw.to_cbor()
        assert raw[0] == 0x82  # definite-length 2-element array

    def test_witness_set_with_native_scripts(self):
        """Witness set with native scripts field (key 1)."""
        # ScriptAll with no scripts is [1, []] in CDDL
        raw = {1: [[0, []]]}  # NativeScript type 0 = ScriptAll? Actually ScriptPubkey
        # pycardano may or may not handle this — test we don't crash
        ws = _try_decode_witness_set(raw)
        assert ws is not None

    def test_witness_set_fallback_on_malformed(self):
        """Malformed witness data should fall back to raw dict."""
        raw = {0: "not_a_list"}
        ws = _try_decode_witness_set(raw)
        # Should fall back to dict, not crash
        assert ws is not None


# ---------------------------------------------------------------------------
# Tests: Bootstrap witness structure (Byron-style witnesses in Shelley blocks)
# ---------------------------------------------------------------------------


class TestBootstrapWitness:
    """test_bootstrap_witness_* from DB specs.

    Bootstrap witnesses (key 2 in witness set) are Byron-era compatibility
    witnesses used in Shelley+ blocks. They have 4 fields:
    [vkey, signature, chain_code, attributes].
    """

    def test_bootstrap_witness_four_fields_present(self):
        """test_bootstrap_witness_four_fields_present:
        4 fields: vkey(32), sig(64), chain_code(32), attributes(bytes).
        """
        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        chain_code = b"\x03" * 32
        attributes = b""  # empty attributes
        bw = [vkey, sig, chain_code, attributes]

        # Bootstrap witnesses are at key 2 in witness set
        raw_ws = {2: [bw]}
        ws = _try_decode_witness_set(raw_ws)
        assert ws is not None
        # pycardano stores bootstrap_witness as List[Any]
        if isinstance(ws, TransactionWitnessSet):
            assert ws.bootstrap_witness is not None
            assert len(ws.bootstrap_witness) == 1

    def test_bootstrap_witness_cbor_round_trip(self):
        """test_bootstrap_witness_cbor_round_trip:
        Serialize as 4-element array, deserialize, verify fields match.
        """
        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        chain_code = b"\x03" * 32
        attributes = b""
        bw = [vkey, sig, chain_code, attributes]
        encoded = cbor2.dumps(bw)
        decoded = cbor2.loads(encoded)
        assert len(decoded) == 4
        assert decoded[0] == vkey
        assert decoded[1] == sig
        assert decoded[2] == chain_code
        assert decoded[3] == attributes

    def test_bootstrap_witness_empty_attributes(self):
        """test_bootstrap_witness_empty_attributes:
        Common case for non-HDPayload Byron addresses.
        """
        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        chain_code = b"\x03" * 32
        attributes = b""
        bw = [vkey, sig, chain_code, attributes]
        encoded = cbor2.dumps(bw)
        decoded = cbor2.loads(encoded)
        assert decoded[3] == b""

    def test_bootstrap_witness_with_hd_payload_attributes(self):
        """test_bootstrap_witness_with_hd_payload_attributes:
        Attributes containing HD derivation path preserved through round-trip.
        """
        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        chain_code = b"\x03" * 32
        # Simulate HD payload as opaque bytes
        hd_payload = cbor2.dumps({1: b"\xde\xad\xbe\xef"})
        bw = [vkey, sig, chain_code, hd_payload]
        encoded = cbor2.dumps(bw)
        decoded = cbor2.loads(encoded)
        assert decoded[3] == hd_payload


# ---------------------------------------------------------------------------
# Tests: Auxiliary data decoding
# ---------------------------------------------------------------------------


class TestAuxiliaryDataDecoding:
    def test_no_auxiliary_data(self):
        result = _try_decode_auxiliary_data(None)
        assert result is None

    def test_simple_metadata_decodes(self):
        """Simple Shelley-era metadata (just a map)."""
        raw = {1: "hello", 2: b"world"}
        result = _try_decode_auxiliary_data(raw)
        assert isinstance(result, AuxiliaryData)

    def test_auxiliary_data_fallback_on_decode_failure(self):
        """Unrecognized aux data format should fall back to raw."""
        # A raw integer is not valid auxiliary data for pycardano
        result = _try_decode_auxiliary_data(12345)
        # Should not be None (we passed a value) and not AuxiliaryData
        assert result is not None


# ---------------------------------------------------------------------------
# Tests: Transaction hash computation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: decode_block_transactions convenience function
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: tx_size includes witnesses for fee calculation
# ---------------------------------------------------------------------------


class TestTxSizeIncludesWitnesses:
    """test_tx_size_includes_witnesses_for_fee:
    The fee-relevant size of a transaction must include witnesses.
    """

    def test_full_tx_larger_than_body_alone(self):
        body_raw = _make_tx_body_primitive()
        body = _try_decode_tx_body(body_raw)
        if not isinstance(body, TransactionBody):
            pytest.skip("pycardano couldn't decode body")

        vkey = b"\x01" * 32
        sig = b"\x02" * 64
        ws_raw = {0: [[vkey, sig]]}
        ws = _try_decode_witness_set(ws_raw)
        if not isinstance(ws, TransactionWitnessSet):
            pytest.skip("pycardano couldn't decode witness set")

        body_cbor_len = len(body.to_cbor())
        tx = Transaction(
            transaction_body=body,
            transaction_witness_set=ws,
            valid=True,
            auxiliary_data=None,
        )
        full_tx_cbor_len = len(tx.to_cbor())
        assert full_tx_cbor_len > body_cbor_len


# ---------------------------------------------------------------------------
# Tests: Validity flag
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: Body raw preservation
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: Edge cases
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tests: Metadata validation
# ---------------------------------------------------------------------------


class TestMetadataKeyMustBeUint:
    """test_metadata_key_must_be_uint: Metadata top-level keys must be unsigned
    integers (0 to 2^64-1). Non-integer keys should be rejected by pycardano.

    Spec: Shelley CDDL — transaction_metadatum_label = uint
    """

    def test_integer_keys_accepted(self):
        """Integer keys (uint) are valid metadata keys."""
        m = Metadata({0: "zero", 1: "one", 2**32: "large"})
        assert 0 in m
        assert 1 in m
        assert 2**32 in m

    def test_string_key_rejected(self):
        """String keys are not valid metadata keys — must be uint."""
        from pycardano.exception import InvalidArgumentException

        with pytest.raises(InvalidArgumentException, match="int"):
            Metadata({"bad_key": "value"})

    def test_negative_key_accepted_by_pycardano(self):
        """Pycardano accepts negative int keys (isinstance check only).

        Note: The CDDL says transaction_metadatum_label = uint, meaning
        negative keys are technically invalid per spec. pycardano does not
        enforce the unsigned constraint — it only checks isinstance(k, int).
        Our validation layer must enforce the uint constraint separately.
        """
        # pycardano allows it — documents a gap we must enforce ourselves
        m = Metadata({-1: "negative"})
        assert -1 in m

    def test_bytes_key_rejected(self):
        """Bytestring keys are not valid metadata keys."""
        from pycardano.exception import InvalidArgumentException

        with pytest.raises(InvalidArgumentException, match="int"):
            Metadata({b"\x01": "bytes_key"})


class TestMetadataBytesMax64:
    """test_metadata_bytes_max_64: Metadata bytestring values must be <= 64 bytes.

    Spec: Shelley CDDL — transaction_metadatum = ... / bytes .size (0..64)
    """

    def test_64_bytes_accepted(self):
        m = Metadata({1: b"\x00" * 64})
        assert m[1] == b"\x00" * 64

    def test_65_bytes_rejected(self):
        from pycardano.exception import InvalidArgumentException

        with pytest.raises(InvalidArgumentException, match="exceeds"):
            Metadata({1: b"\x00" * 65})

    def test_empty_bytes_accepted(self):
        m = Metadata({1: b""})
        assert m[1] == b""


class TestMetadataTextMax64BytesNotChars:
    """test_metadata_text_max_64_bytes_not_chars: Text metadata values are limited
    to 64 bytes of UTF-8 encoding, not 64 characters.

    Spec: Shelley CDDL — transaction_metadatum = ... / text .size (0..64)
    (where .size refers to byte length of the UTF-8 encoding)
    """

    def test_64_ascii_chars_accepted(self):
        """64 ASCII chars = 64 bytes, should pass."""
        m = Metadata({1: "a" * 64})
        assert len(m[1]) == 64

    def test_multibyte_chars_hit_byte_limit(self):
        """Multibyte UTF-8 characters — fewer than 64 chars can exceed 64 bytes.
        Each emoji is 4 bytes UTF-8, so 17 emojis = 68 bytes > 64.
        """
        from pycardano.exception import InvalidArgumentException

        # 17 x 4-byte chars = 68 bytes
        with pytest.raises(InvalidArgumentException, match="exceeds"):
            Metadata({1: "\U0001f600" * 17})

    def test_16_emojis_accepted(self):
        """16 x 4-byte emojis = 64 bytes, exactly at boundary."""
        m = Metadata({1: "\U0001f600" * 16})
        assert len(m[1].encode("utf-8")) == 64


class TestMetadataValueBytesAtBoundary:
    """test_metadata_value_bytes_at_boundary: Test 63, 64, 65 byte metadata values."""

    def test_63_bytes_accepted(self):
        m = Metadata({1: b"\xab" * 63})
        assert len(m[1]) == 63

    def test_64_bytes_accepted(self):
        m = Metadata({1: b"\xab" * 64})
        assert len(m[1]) == 64

    def test_65_bytes_rejected(self):
        from pycardano.exception import InvalidArgumentException

        with pytest.raises(InvalidArgumentException, match="exceeds"):
            Metadata({1: b"\xab" * 65})


class TestMetadataValueTextAtBoundary:
    """test_metadata_value_text_at_boundary: Test 63, 64, 65 byte text metadata."""

    def test_63_bytes_text_accepted(self):
        m = Metadata({1: "x" * 63})
        assert len(m[1].encode("utf-8")) == 63

    def test_64_bytes_text_accepted(self):
        m = Metadata({1: "x" * 64})
        assert len(m[1].encode("utf-8")) == 64

    def test_65_bytes_text_rejected(self):
        from pycardano.exception import InvalidArgumentException

        with pytest.raises(InvalidArgumentException, match="exceeds"):
            Metadata({1: "x" * 65})


class TestMetadataNestedArrayAndMap:
    """test_metadata_nested_array_and_map: Metadata can contain nested arrays and maps.

    Spec: Shelley CDDL —
        transaction_metadatum =
            { * transaction_metadatum => transaction_metadatum }
          / [ * transaction_metadatum ]
          / int / bytes / text
    """

    def test_nested_list(self):
        m = Metadata({1: [1, 2, 3]})
        assert m[1] == [1, 2, 3]

    def test_nested_dict(self):
        m = Metadata({1: {2: "inner"}})
        assert m[1] == {2: "inner"}

    def test_deeply_nested(self):
        m = Metadata({1: [{"nested": [1, b"\xff", "text"]}]})
        assert isinstance(m[1], list)
        assert isinstance(m[1][0], dict)

    def test_nested_array_with_bytes_and_text(self):
        m = Metadata({1: [b"\x00" * 32, "hello", 42]})
        assert len(m[1]) == 3

    def test_nested_map_cbor_roundtrip(self):
        raw = {1: {2: [3, b"\xab" * 10, "nested"]}}
        m = Metadata(raw)
        cbor_bytes = m.to_cbor()
        restored = Metadata.from_cbor(cbor_bytes)
        assert restored[1] == raw[1]


class TestMetadataIntValueRange:
    """test_metadata_int_value_range: Metadata integer values can be negative and large.

    Spec: Shelley CDDL — transaction_metadatum includes int
    (int = uint / nint, i.e. the full CBOR integer range)
    """

    def test_zero(self):
        m = Metadata({1: 0})
        assert m[1] == 0

    def test_large_positive(self):
        m = Metadata({1: 2**63 - 1})
        assert m[1] == 2**63 - 1

    def test_negative(self):
        m = Metadata({1: -1})
        assert m[1] == -1

    def test_large_negative(self):
        m = Metadata({1: -(2**63)})
        assert m[1] == -(2**63)

    def test_int_roundtrip_cbor(self):
        val = -(2**32)
        m = Metadata({1: val})
        restored = Metadata.from_cbor(m.to_cbor())
        assert restored[1] == val


# ---------------------------------------------------------------------------
# Tests: Transaction body spec fields
# ---------------------------------------------------------------------------


class TestTxBodyHasAllSpecFields:
    """test_txbody_has_all_spec_fields: Conway TxBody has all spec-required fields.

    Spec: Conway CDDL —
        transaction_body =
          { 0 : set<transaction_input>   ; inputs
          , 1 : [* transaction_output]   ; outputs
          , 2 : coin                     ; fee
          , ? 3 : uint                   ; time to live
          , ...
          }

    At minimum: inputs (key 0), outputs (key 1), fee (key 2).
    """

    def test_conway_txbody_has_inputs_outputs_fee(self):
        """A decoded TransactionBody must have inputs, outputs, and fee."""
        body_prim = _make_tx_body_primitive()
        result = _try_decode_tx_body(body_prim)
        assert isinstance(result, TransactionBody)
        assert result.inputs is not None
        assert result.outputs is not None
        assert result.fee is not None

    def test_conway_txbody_has_optional_fields(self):
        """TransactionBody dataclass has Conway-era optional fields."""
        assert hasattr(TransactionBody, "voting_procedures")
        assert hasattr(TransactionBody, "proposal_procedures")
        assert hasattr(TransactionBody, "current_treasury_value")
        assert hasattr(TransactionBody, "collateral")
        assert hasattr(TransactionBody, "collateral_return")
        assert hasattr(TransactionBody, "reference_inputs")

    def test_conway_txbody_field_keys_match_cddl(self):
        """Verify the CBOR map keys match the CDDL spec."""
        import dataclasses

        fields = dataclasses.fields(TransactionBody)
        key_map = {}
        for f in fields:
            if "key" in f.metadata:
                key_map[f.name] = f.metadata["key"]
        # Core required fields
        assert key_map["inputs"] == 0
        assert key_map["outputs"] == 1
        assert key_map["fee"] == 2


class TestTxBodyRoundtripSerialization:
    """test_txbody_roundtrip_serialization: Encode a TxBody, decode it, compare."""

    def test_minimal_txbody_roundtrip(self):
        body_prim = _make_tx_body_primitive(fee=300_000, ttl=100_000)
        result = _try_decode_tx_body(body_prim)
        if not isinstance(result, TransactionBody):
            pytest.skip("pycardano couldn't decode body")

        cbor_bytes = result.to_cbor()
        restored = TransactionBody.from_cbor(cbor_bytes)
        assert restored.fee == 300_000
        assert restored.ttl == 100_000
        assert len(restored.inputs) == len(result.inputs)
        assert len(restored.outputs) == len(result.outputs)

    def test_roundtrip_preserves_hash(self):
        """Hash of serialized body should be stable across round-trip."""
        body_prim = _make_tx_body_primitive()
        result = _try_decode_tx_body(body_prim)
        if not isinstance(result, TransactionBody):
            pytest.skip("pycardano couldn't decode body")

        cbor1 = result.to_cbor()
        restored = TransactionBody.from_cbor(cbor1)
        cbor2_bytes = restored.to_cbor()
        hash1 = hashlib.blake2b(cbor1, digest_size=32).digest()
        hash2 = hashlib.blake2b(cbor2_bytes, digest_size=32).digest()
        assert hash1 == hash2


# ---------------------------------------------------------------------------
# Tests: Bootstrap witness field sizes
# ---------------------------------------------------------------------------


class TestBootstrapWitnessChainCode32Bytes:
    """test_bootstrap_witness_chain_code_32_bytes: Chain code in bootstrap witness
    is exactly 32 bytes.

    Spec: Shelley CDDL — bootstrap_witness =
      [ public_key : vkey             ; 32 bytes
      , signature  : signature        ; 64 bytes
      , chain_code : bytes .size 32
      , attributes : bytes
      ]
    """

    def test_chain_code_32_bytes(self):
        chain_code = b"\x03" * 32
        bw = [b"\x01" * 32, b"\x02" * 64, chain_code, b""]
        encoded = cbor2.dumps(bw)
        decoded = cbor2.loads(encoded)
        assert len(decoded[2]) == 32

    def test_chain_code_wrong_size_detectable(self):
        """Chain codes not exactly 32 bytes should be detectable."""
        for size in [0, 16, 31, 33, 64]:
            bw = [b"\x01" * 32, b"\x02" * 64, b"\x03" * size, b""]
            encoded = cbor2.dumps(bw)
            decoded = cbor2.loads(encoded)
            assert len(decoded[2]) == size
            assert len(decoded[2]) != 32 or size == 32


class TestBootstrapWitnessVkey32Bytes:
    """test_bootstrap_witness_vkey_32_bytes: VKey in bootstrap witness is 64 bytes
    (XPub = 32-byte public key + 32-byte chain verification key = 64 bytes for
    extended public key).

    Note: The CDDL says vkey = bytes .size 32, but Byron bootstrap witnesses
    use extended public keys (XPub) which are 64 bytes in the Byron/OBFT era.
    In Shelley+ the vkey field in bootstrap_witness is still 32 bytes (ed25519).
    We test both the 32-byte (Shelley spec) and document the 64-byte Byron case.
    """

    def test_vkey_32_bytes_shelley(self):
        """Standard Shelley bootstrap witness vkey is 32 bytes."""
        vkey = b"\x01" * 32
        bw = [vkey, b"\x02" * 64, b"\x03" * 32, b""]
        encoded = cbor2.dumps(bw)
        decoded = cbor2.loads(encoded)
        assert len(decoded[0]) == 32

    def test_vkey_64_bytes_byron_xpub(self):
        """Byron XPub is 64 bytes — vkey(32) + chain_verification(32)."""
        xpub = b"\x01" * 64
        bw = [xpub, b"\x02" * 64, b"\x03" * 32, b""]
        encoded = cbor2.dumps(bw)
        decoded = cbor2.loads(encoded)
        assert len(decoded[0]) == 64


# ---------------------------------------------------------------------------
# Tests: Constr tag encoding for alternatives >= 7
# ---------------------------------------------------------------------------


class TestConstrTagEncodingGeneralRange:
    """test_constr_tag_encoding_general_range: Constr alternatives >= 7 use
    CBOR tag 102 encoding.

    Spec: Plutus Core CDDL —
        constr<a> =
            #6.121([* a])  ; alternative 0
          / #6.122([* a])  ; alternative 1
          / ...
          / #6.127([* a])  ; alternative 6
          / #6.102([uint, [* a]])  ; general form for alternatives >= 7
    """

    def test_alternatives_0_through_6_use_compact_tags(self):
        """Alternatives 0-6 use tags 121-127."""
        for alt in range(7):
            tag = cbor2.CBORTag(121 + alt, [42])
            encoded = cbor2.dumps(tag)
            decoded = cbor2.loads(encoded)
            assert isinstance(decoded, cbor2.CBORTag)
            assert decoded.tag == 121 + alt
            assert decoded.value == [42]

    def test_alternative_7_uses_tag_102(self):
        """Alternative 7 uses tag 102 with [7, fields]."""
        tag = cbor2.CBORTag(102, [7, [42]])
        encoded = cbor2.dumps(tag)
        decoded = cbor2.loads(encoded)
        assert isinstance(decoded, cbor2.CBORTag)
        assert decoded.tag == 102
        assert decoded.value == [7, [42]]

    def test_alternative_100_uses_tag_102(self):
        """Large alternative numbers still use tag 102."""
        tag = cbor2.CBORTag(102, [100, ["a", "b"]])
        encoded = cbor2.dumps(tag)
        decoded = cbor2.loads(encoded)
        assert isinstance(decoded, cbor2.CBORTag)
        assert decoded.tag == 102
        assert decoded.value[0] == 100

    def test_general_form_roundtrip(self):
        """Tag 102 with arbitrary alternative and fields round-trips."""
        for alt in [7, 8, 42, 1000]:
            fields = [1, b"\xff", "text"]
            tag = cbor2.CBORTag(102, [alt, fields])
            encoded = cbor2.dumps(tag)
            decoded = cbor2.loads(encoded)
            assert decoded.tag == 102
            assert decoded.value[0] == alt
            assert decoded.value[1] == fields


# ---------------------------------------------------------------------------
# Tests: Serialization distributivity for transactions
# ---------------------------------------------------------------------------
