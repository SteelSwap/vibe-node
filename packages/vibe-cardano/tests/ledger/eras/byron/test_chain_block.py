"""The Byron chain decoders (``Cardano.Chain.*``, m7.2.13a) against Haskell's goldens and source.

Evidence, all from Haskell (cardano-ledger 8af7a3a9):

* every Byron ledger golden a block decoder of this module covers decodes
  in full (no bytes left) at ``byronProtVer``. The goldens are
  ``goldenTestCBOR``/``deprecatedGoldenDecode`` cases of
  vendor/cardano-ledger/eras/byron/ledger/impl/testlib/Test/Cardano/Chain/*/CBOR.hs
  (the line of each is in :data:`GOLDENS`); the values are checked against
  the examples they were written from where the example is literal;
* failures are transcribed from the decoder source, with its file and line.

The goldens are those ``tests/conformance/divergences/byron-deferred.toml``
lists as deferred; they are read here as bytes only (no golden adapter is
registered for them).
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, TypeVar

import pytest

from vibe.cardano.binary.decoder import decode_full, decode_non_empty_list
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
)
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.byron import binary as bb
from vibe.cardano.ledger.eras.byron import crypto
from vibe.cardano.ledger.eras.byron.chain import common, delegation, slotting, ssc, update, utxo
from vibe.cardano.ledger.eras.byron.chain.block import block, body, boundary, header, proof

pytestmark = [pytest.mark.golden]

E = TypeVar("E", bound=BaseException)

REPO = Path(__file__).resolve().parents[6]
LEDGER_GOLDEN = REPO / "vendor/cardano-ledger/eras/byron/ledger/impl/golden/cbor"

needs_goldens = pytest.mark.skipif(
    not LEDGER_GOLDEN.is_dir(), reason="vendor/cardano-ledger is not checked out"
)

#: ``exampleEs = EpochSlots 50`` (Block/CBOR.hs:89-90), the epoch size of the Header golden.
EXAMPLE_ES = 50


def _header(d: Decoder) -> header.AHeader:
    return header.decode_a_header(d, EXAMPLE_ES)


def _non_empty(dec: Callable[[Decoder], Any]) -> Callable[[Decoder], Any]:
    return lambda d: decode_non_empty_list(d, dec)


#: case (under byron-ledger/cbor/) -> (decoder, the Haskell golden test's line).
GOLDENS: dict[str, tuple[Callable[[Decoder], Any], str]] = {
    "block/BlockSignature": (header.decode_block_signature, "Block/CBOR.hs:145"),
    "block/Body": (body.decode_body, "Block/CBOR.hs:235"),
    "block/BoundaryBlockHeader": (header.decode_a_boundary_header, "Block/CBOR.hs:155-160"),
    "block/BoundaryBody": (boundary.drop_boundary_body, "Block/CBOR.hs:189-194"),
    "block/BoundaryConsensusData": (
        boundary.decode_boundary_consensus_data,
        "Block/CBOR.hs:200-205",
    ),
    "block/BoundaryProof": (bb.drop_bytes, "Block/CBOR.hs:228"),
    "block/Header": (_header, "Block/CBOR.hs:92-99"),
    "block/HeaderHash": (crypto.decode_hash, "Block/CBOR.hs:213"),
    "block/Proof": (proof.decode_proof, "Block/CBOR.hs:245"),
    "common/AddrType_R": (common.decode_addr_type, "Common/CBOR.hs:158"),
    "common/AddrType_VK": (common.decode_addr_type, "Common/CBOR.hs:155"),
    "common/Address0": (common.decode_address, "Common/CBOR.hs:101"),
    "common/Address1": (common.decode_address, "Common/CBOR.hs:104"),
    "common/Address2": (common.decode_address, "Common/CBOR.hs:107"),
    "common/Address3": (common.decode_address, "Common/CBOR.hs:110"),
    "common/Address4": (common.decode_address, "Common/CBOR.hs:113"),
    "common/Attributes": (common.decode_unit_attributes, "Common/CBOR.hs:258"),
    "common/ChainDifficulty": (common.decode_chain_difficulty, "Common/CBOR.hs:177-180"),
    "common/Lovelace": (common.decode_lovelace, "Common/CBOR.hs:189-192"),
    "common/LovelacePortion": (common.decode_lovelace_portion, "Common/CBOR.hs:207-210"),
    "common/MerkleRoot": (common.decode_merkle_root, "Common/CBOR.hs:282"),
    "common/TxFeePolicy_Linear": (common.decode_tx_fee_policy, "Common/CBOR.hs:229-234"),
    "common/TxSizeLinear": (common.decode_tx_size_linear, "Common/CBOR.hs:243-248"),
    "delegation/Certificate": (delegation.decode_certificate, "Delegation/CBOR.hs:31"),
    "delegation/DlgPayload": (delegation.decode_dlg_payload, "Delegation/CBOR.hs:44"),
    "slotting/EpochAndSlotCount": (slotting.decode_epoch_and_slot_count, "Slotting/CBOR.hs:64"),
    "ssc/SscPayload_CertificatesPayload": (ssc.drop_ssc_payload, "Ssc/CBOR.hs:117"),
    "ssc/SscPayload_CommitmentsPayload": (ssc.drop_ssc_payload, "Ssc/CBOR.hs:96"),
    "ssc/SscPayload_OpeningsPayload": (ssc.drop_ssc_payload, "Ssc/CBOR.hs:103"),
    "ssc/SscPayload_SharesPayload": (ssc.drop_ssc_payload, "Ssc/CBOR.hs:110"),
    "ssc/SscProof_CertificatesProof": (ssc.drop_ssc_proof, "Ssc/CBOR.hs:152"),
    "ssc/SscProof_CommitmentsProof": (ssc.drop_ssc_proof, "Ssc/CBOR.hs:131"),
    "ssc/SscProof_OpeningsProof": (ssc.drop_ssc_proof, "Ssc/CBOR.hs:138"),
    "ssc/SscProof_SharesProof": (ssc.drop_ssc_proof, "Ssc/CBOR.hs:145"),
    "update/InstallerHash": (update.decode_installer_hash, "Update/CBOR.hs:158"),
    "update/Payload": (update.decode_update_payload, "Update/CBOR.hs:168"),
    "update/Proof": (crypto.decode_hash, "Update/CBOR.hs:179"),
    "update/Proposal": (update.decode_proposal, "Update/CBOR.hs:189"),
    "update/ProtocolParametersUpdate": (
        update.decode_protocol_parameters_update,
        "Update/CBOR.hs:96",
    ),
    "update/ProtocolVersion": (update.decode_protocol_version, "Update/CBOR.hs:72"),
    "update/SoftforkRule": (update.decode_softfork_rule, "Update/CBOR.hs:121"),
    "update/SoftwareVersion": (update.decode_software_version, "Update/CBOR.hs:137"),
    "update/UpId": (crypto.decode_hash, "Update/CBOR.hs:220"),
    "update/Vote": (update.decode_vote, "Update/CBOR.hs:210"),
    "utxo/Tx": (utxo.decode_tx, "UTxO/CBOR.hs:82"),
    "utxo/TxAttributes": (common.decode_unit_attributes, "UTxO/CBOR.hs:94"),
    "utxo/TxId": (crypto.decode_hash, "UTxO/CBOR.hs:133"),
    "utxo/TxInList": (_non_empty(utxo.decode_tx_in), "UTxO/CBOR.hs:143"),
    "utxo/TxInWitness_RedeemWitness": (utxo.decode_tx_in_witness, "UTxO/CBOR.hs:158"),
    "utxo/TxInWitness_VKWitness": (utxo.decode_tx_in_witness, "UTxO/CBOR.hs:153"),
    "utxo/TxIn_Utxo": (utxo.decode_tx_in, "UTxO/CBOR.hs:123"),
    "utxo/TxOut": (utxo.decode_tx_out, "UTxO/CBOR.hs:181"),
    "utxo/TxOut1": (utxo.decode_tx_out, "UTxO/CBOR.hs:184"),
    "utxo/TxOutList": (_non_empty(utxo.decode_tx_out), "UTxO/CBOR.hs:171"),
    "utxo/TxPayload1": (utxo.decode_tx_payload, "UTxO/CBOR.hs:194"),
    "utxo/TxProof": (proof.decode_tx_proof, "UTxO/CBOR.hs:204"),
    "utxo/TxWitness": (utxo.decode_tx_witness, "UTxO/CBOR.hs:249"),
}


def _golden(case: str) -> bytes:
    from vibe.tools.conformance.golden import check_mode, golden_case

    case_id = f"byron-ledger/cbor/{case}"
    assert check_mode(case_id) != "unread", f"no Haskell test reads {case_id}"
    return golden_case(case_id, REPO).data


def _decode(dec: Callable[[Decoder], Any], data: bytes) -> Any:
    return decode_full(bb.BYRON_PROT_VER, "Byron", dec, data)


def _cause(e: BaseException, cls: type[E]) -> E:
    c: BaseException | None = e
    while c is not None and not isinstance(c, cls):
        c = c.__cause__
    assert c is not None, f"no {cls.__name__} behind {e!r}"
    return c


def _fails(dec: Callable[[Decoder], Any], data: bytes) -> DecoderError:
    with pytest.raises(DecoderError) as info:
        _decode(dec, data)
    return info.value


def _enc(build: Callable[[Encoder], None]) -> bytes:
    e = Encoder(bb.BYRON_PROT_VER)
    build(e)
    return e.result()


# ---------------------------------------------------------------------------
# Goldens
# ---------------------------------------------------------------------------


@needs_goldens
@pytest.mark.parametrize("case", sorted(GOLDENS), ids=sorted(GOLDENS))
def test_ledger_golden_decodes(case: str) -> None:
    """Haskell decodes each golden at ``byronProtVer``; so does vibe, to the last byte."""
    dec, _where = GOLDENS[case]
    _decode(dec, _golden(case))


@needs_goldens
def test_header_golden_values() -> None:
    """``exampleHeader`` (Block/CBOR.hs:265-285): magic 7, ``exampleHeaderHash`` as
    the previous hash, difficulty 9999 (Common/Example.hs:83-84), slot
    ``toSlotNumber 50 (EpochAndSlotCount 11 47)`` = 597 (Slotting/Example.hs:19-23),
    ``exampleProtocolVersion`` 1.1.1 and ``exampleSoftwareVersion`` "Golden" 99
    (Update/Example.hs:61, 175); its annotation is the whole golden.
    """
    data = _golden("block/Header")
    hdr = _decode(_header, data)
    assert hdr.protocol_magic_id == 7
    assert hdr.prev_hash == _decode(crypto.decode_hash, _golden("block/HeaderHash"))
    assert hdr.difficulty == 9999
    assert hdr.epoch_and_slot == slotting.EpochAndSlotCount(11, 47)
    assert hdr.slot == 11 * EXAMPLE_ES + 47
    assert hdr.protocol_version == update.ProtocolVersion(1, 1, 1)
    assert hdr.software_version == update.SoftwareVersion("Golden", 99)
    assert hdr.annotation == data
    assert hdr.signature.delegation_certificate.epoch == 5  # EpochNumber 5 (:282)


@needs_goldens
def test_common_golden_values() -> None:
    """The literal examples of Common/CBOR.hs and Slotting/Example.hs."""
    assert _decode(common.decode_chain_difficulty, _golden("common/ChainDifficulty")) == 9999
    assert _decode(common.decode_lovelace, _golden("common/Lovelace")) == 9732  # :192
    # rationalToLovelacePortion 9702e-15 (:210): 9702 of 1e15.
    assert _decode(common.decode_lovelace_portion, _golden("common/LovelacePortion")) == 9702
    expected = common.TxSizeLinear(99, 777)  # mkKnownLovelace @99, 777 (:232-233, 246-247)
    assert _decode(common.decode_tx_size_linear, _golden("common/TxSizeLinear")) == expected
    assert _decode(common.decode_tx_fee_policy, _golden("common/TxFeePolicy_Linear")) == expected
    assert _decode(
        slotting.decode_epoch_and_slot_count, _golden("slotting/EpochAndSlotCount")
    ) == slotting.EpochAndSlotCount(11, 47)
    assert _decode(common.decode_addr_type, _golden("common/AddrType_VK")) == 0
    assert _decode(common.decode_addr_type, _golden("common/AddrType_R")) == 2


@needs_goldens
def test_tx_in_golden_value() -> None:
    """``exampleTxInUtxo = TxInUtxo exampleHashTx 47`` (UTxO/Example.hs:87-88)."""
    tx_in = _decode(utxo.decode_tx_in, _golden("utxo/TxIn_Utxo"))
    assert tx_in == utxo.TxIn(_decode(crypto.decode_hash, _golden("utxo/TxId")), 47)


@needs_goldens
def test_annotations_are_the_bytes_read() -> None:
    """``ATxAux``, ``ACertificate``, ``AProposal`` and ``AVote`` keep their bytes
    (``annotatedDecoder``; CU/TxAux.hs:108-115, CD/Certificate.hs:209-218,
    CP/Proposal.hs:157-172, CP/Vote.hs:199-209).
    """
    for case, dec in (
        ("delegation/Certificate", delegation.decode_certificate),
        ("update/Proposal", update.decode_proposal),
        ("update/Vote", update.decode_vote),
        ("update/Payload", update.decode_update_payload),
        ("delegation/DlgPayload", delegation.decode_dlg_payload),
    ):
        data = _golden(case)
        assert _decode(dec, data).annotation == data, case
    payload = _golden("utxo/TxPayload1")
    auxes = _decode(utxo.decode_tx_payload, payload)
    assert b"".join(a.annotation for a in auxes) == payload[1:-1]  # inside 9f .. ff
    for aux in auxes:
        assert aux.annotation == b"\x82" + aux.tx_bytes + aux.witness_bytes
        assert _decode(utxo.decode_tx, aux.tx_bytes) == aux.tx


# ---------------------------------------------------------------------------
# Failures, transcribed from the decoders
# ---------------------------------------------------------------------------


def _tag(cls: type[E], e: BaseException) -> E:
    return _cause(e, cls)


def test_block_or_boundary_unknown_tag() -> None:
    """``decCBORABlockOrBoundary``: ``t -> cborError $ DecoderErrorUnknownTag "Block" t``
    (Chain/Block/Block.hs:413-419).
    """
    e = _tag(
        DecoderErrorUnknownTag,
        _fails(lambda d: block.decode_a_block_or_boundary(d, 10), bytes.fromhex("820280")),
    )
    assert (e.label, e.tag) == ("Block", 2)
    e2 = _tag(
        DecoderErrorSizeMismatch,
        _fails(lambda d: block.decode_a_block_or_boundary(d, 10), bytes.fromhex("8301")),
    )
    assert (e2.label, e2.expected, e2.actual) == ("Block", 2, 3)


def test_block_and_boundary_sizes() -> None:
    """``enforceSize "Block" 3`` (Block.hs:326-334) and ``enforceSize "BoundaryBlock" 3``
    (Block.hs:483-498); the header's ``enforceSize "Header" 5`` (Header.hs:351-390)
    and ``enforceSize "BoundaryHeader" 5`` (Header.hs:613-626).
    """
    cases = (
        (lambda d: block.decode_a_block(d, 10), "82", "Block", 3, 2),
        (block.decode_a_boundary_block, "84", "BoundaryBlock", 3, 4),
        (lambda d: header.decode_a_header(d, 10), "84", "Header", 5, 4),
        (header.decode_a_boundary_header, "86", "BoundaryHeader", 5, 6),
        (body.decode_body, "83", "Body", 4, 3),
        (proof.decode_proof, "85", "Proof", 4, 5),
    )
    for dec, head, label, expected, actual in cases:
        e = _tag(DecoderErrorSizeMismatch, _fails(dec, bytes.fromhex(head)))
        assert (e.label, e.expected, e.actual) == (label, expected, actual)


def test_block_signature_tags() -> None:
    """Only ``2`` (a heavyweight delegation signature) is decoded; tags 0 and 1
    fail with ``DecoderErrorUnknownTag "BlockSignature"`` (Header.hs:691-700).
    """
    for t in (0, 1, 3):
        e = _tag(
            DecoderErrorUnknownTag, _fails(header.decode_block_signature, bytes([0x82, t, 0x80]))
        )
        assert (e.label, e.tag) == ("BlockSignature", t)


def test_empty_attributes() -> None:
    """``dropEmptyAttributes``: a non-empty map is ``DecoderErrorSizeMismatch
    "Attributes" 0 len`` (CC/Attributes.hs:241-244).
    """
    e = _tag(
        DecoderErrorSizeMismatch, _fails(common.drop_empty_attributes, bytes.fromhex("a10040"))
    )
    assert (e.label, e.expected, e.actual) == ("Attributes", 0, 1)
    _decode(common.drop_empty_attributes, b"\xa0")


def test_attributes_keys_are_strictly_ascending() -> None:
    """``decCBOR @(Map Word8 LByteString)`` at version 1 is ``decodeMap``'s
    canonical branch: keys must ascend strictly (LB/Decoding/Decoder.hs:791-797).
    """
    with pytest.raises(DecoderError):
        _decode(common.decode_unit_attributes, bytes.fromhex("a2014000 40"))
    attrs = _decode(common.decode_unit_attributes, bytes.fromhex("a200400140"))
    assert dict(attrs.remain) == {0: b"", 1: b""}


def test_boundary_genesis_tag_and_epoch_zero() -> None:
    """The previous hash of an EBB is the genesis hash (``Left``) when its epoch
    is 0 or its extra data has ``255 => "Genesis"`` (Header.hs:613-626,
    Boundary.hs:61-67); otherwise it is a header hash.
    """

    def ebb(epoch: int, attrs: dict[int, bytes]) -> bytes:
        def build(e: Encoder) -> None:
            e.encode_list_len(5)
            e.encode_int(764824073)  # Int32 protocol magic, dropped
            e.encode_bytes(b"\x11" * 32)
            e.encode_bytes(b"\x22" * 32)  # BoundaryBodyProof, dropped
            e.encode_list_len(2)
            e.encode_word64(epoch)
            e.encode_list_len(1)
            e.encode_word64(0)
            e.encode_list_len(1)
            e.encode_map_len(len(attrs))
            for k in sorted(attrs):
                e.encode_word8(k)
                e.encode_bytes(attrs[k])

        return _enc(build)

    cases = (
        (0, {}, True),
        (5, {}, False),
        (5, {255: b"Genesis"}, True),
        (5, {255: b"genesis"}, False),
        (5, {254: b"Genesis"}, False),
    )
    for epoch, attrs, genesis in cases:
        data = ebb(epoch, attrs)
        hdr = _decode(header.decode_a_boundary_header, data)
        assert hdr.prev_is_genesis is genesis, (epoch, attrs)
        assert hdr.epoch == epoch
        assert hdr.annotation == data
        assert block.abob_hdr_prev_hash(hdr) == (None if genesis else b"\x11" * 32)
        assert (
            block.abob_hdr_slot_no(10, hdr) == 10 * epoch
        )  # boundaryBlockSlot (Block.hs:533-539)


def test_lovelace_bounds() -> None:
    """``mkLovelace``: above ``maxLovelaceVal = 45e15`` is
    ``DecoderErrorCustom "Lovelace" (sformat build err)`` (CC/Lovelace.hs:107-111, 179-187).
    """
    ok = _enc(lambda e: e.encode_word64(common.MAX_LOVELACE_VAL))
    assert _decode(common.decode_lovelace, ok) == common.MAX_LOVELACE_VAL
    bad = _enc(lambda e: e.encode_word64(common.MAX_LOVELACE_VAL + 1))
    e = _tag(DecoderErrorCustom, _fails(common.decode_lovelace, bad))
    assert e.label == "Lovelace"
    assert e.message == "Lovelace value, 45000000000000001, exceeds maximum, 45000000000000000"


def test_lovelace_portion_bounds() -> None:
    """``fail "LovelacePortion: value out of bounds [0..1e15]"`` (CC/LovelacePortion.hs:78-83)."""
    ok = _enc(lambda e: e.encode_word64(common.LOVELACE_PORTION_DENOMINATOR))
    assert _decode(common.decode_lovelace_portion, ok) == common.LOVELACE_PORTION_DENOMINATOR
    bad = _enc(lambda e: e.encode_word64(common.LOVELACE_PORTION_DENOMINATOR + 1))
    e = _fails(common.decode_lovelace_portion, bad)
    assert isinstance(e, DecoderErrorDeserialiseFailure)
    assert e.message == "LovelacePortion: value out of bounds [0..1e15]"


def test_unknown_tags() -> None:
    """``DecoderErrorUnknownTag`` for ``AddrType`` (CC/AddrSpendingData.hs:108-113),
    ``TxIn`` (CU/Tx.hs:171-177), ``TxInWitness`` (CU/TxWitness.hs:118-128),
    ``TxFeePolicy`` (CC/TxFeePolicy.hs:93-99), ``SscPayload``/``SscProof``
    (Ssc.hs:76-95, 169-188).
    """
    cases = (
        (common.decode_addr_type, "01", "AddrType", 1),
        (utxo.decode_tx_in, "8201d8184100", "TxIn", 1),
        (utxo.decode_tx_in_witness, "8201d8184100", "TxInWitness", 1),
        (common.decode_tx_fee_policy, "8201d8184100", "TxFeePolicy", 1),
        (ssc.drop_ssc_payload, "8204", "SscPayload", 4),
        (ssc.drop_ssc_proof, "8204", "SscProof", 4),
    )
    for dec, hexdata, label, tag in cases:
        e = _tag(DecoderErrorUnknownTag, _fails(dec, bytes.fromhex(hexdata)))
        assert (e.label, e.tag) == (label, tag)


def test_match_size_quirks() -> None:
    """``matchSize "TxInWitness.VKWitness" len 2`` passes the *encoded* length as
    the requested size (CU/TxWitness.hs:118-128); ``dropSscPayload``'s
    ``matchSize "CertificatesPayload" 2 actualLen`` the other way round (Ssc.hs:76-95).
    """
    e = _tag(DecoderErrorSizeMismatch, _fails(utxo.decode_tx_in_witness, bytes.fromhex("8300")))
    assert (e.label, e.expected, e.actual) == ("TxInWitness.VKWitness", 3, 2)
    e = _tag(DecoderErrorSizeMismatch, _fails(utxo.decode_tx_in_witness, bytes.fromhex("8102")))
    assert (e.label, e.expected, e.actual) == ("TxInWitness.RedeemWitness", 1, 2)
    e = _tag(DecoderErrorSizeMismatch, _fails(ssc.drop_ssc_payload, bytes.fromhex("8303")))
    assert (e.label, e.expected, e.actual) == ("CertificatesPayload", 2, 3)
    e = _tag(DecoderErrorSizeMismatch, _fails(ssc.drop_ssc_proof, bytes.fromhex("8200")))
    assert (e.label, e.expected, e.actual) == ("CommitmentsProof", 3, 2)


def test_tx_lists_are_indefinite_and_non_empty() -> None:
    """``decodeList`` at version 1 is ``decodeListWith`` (indefinite only;
    LB/Decoding/Decoder.hs:537-557) and ``NonEmpty`` fails "Empty list found,
    expected non-empty" (Decoder.hs:545-551; CU/Tx.hs:110-113).
    """
    e = _fails(utxo.decode_tx, bytes.fromhex("839fff9fffa0"))
    assert isinstance(e, DecoderErrorDeserialiseFailure)
    assert e.message == "Empty list found, expected non-empty"
    with pytest.raises(DecoderError):
        _decode(utxo.decode_tx_payload, b"\x80")
    assert _decode(utxo.decode_tx_payload, b"\x9f\xff") == ()


def test_tx_witness_is_a_definite_vector() -> None:
    """``TxWitness = Vector TxInWitness``: ``decodeVector`` reads a definite
    list (LB/Decoding/Decoder.hs:1130-1136).
    """
    assert _decode(utxo.decode_tx_witness, b"\x80") == ()
    with pytest.raises(DecoderError):
        _decode(utxo.decode_tx_witness, b"\x9f\xff")


@needs_goldens
def test_address_crc_is_checked() -> None:
    """``decodeCrcProtected`` fails when the CRC32 of the payload differs
    (CC/CBOR.hs:120-140).
    """
    data = bytearray(_golden("common/Address0"))
    data[-1] ^= 1
    e = _fails(common.decode_address, bytes(data))
    assert isinstance(e, DecoderErrorDeserialiseFailure)
    assert e.message.startswith("decodeCrcProtected, expected CRC ")
    assert "was not the computed one, which was" in e.message


def test_hash_size_is_checked() -> None:
    """``AbstractHash``'s decoder takes exactly 32 bytes (Blake2b-256) or 28
    (an address root, Blake2b-224).
    """
    e = _tag(
        DecoderErrorCustom, _fails(crypto.decode_hash, _enc(lambda e: e.encode_bytes(b"\0" * 31)))
    )
    assert e.label == "AbstractHash"
    _decode(crypto.decode_hash, _enc(lambda e: e.encode_bytes(b"\0" * 32)))


def test_tx_size_linear_rounds_to_lovelace() -> None:
    """``TxSizeLinear``'s ``a`` is ``mkLovelace . round`` of a ``Nano`` count
    (CC/TxSizeLinear.hs:70-79); ``b`` stays a ``Rational``.
    """

    def tsl(a: int, b: int) -> bytes:
        def build(e: Encoder) -> None:
            e.encode_list_len(2)
            e.encode_integer(a)
            e.encode_integer(b)

        return _enc(build)

    assert _decode(common.decode_tx_size_linear, tsl(1_500_000_000, 10**9)) == common.TxSizeLinear(
        2, 1
    )
    assert _decode(common.decode_tx_size_linear, tsl(2_500_000_000, 1)) == common.TxSizeLinear(
        2, Fraction(1, 10**9)
    )
    e = _tag(
        DecoderErrorCustom,
        _fails(common.decode_tx_size_linear, tsl((common.MAX_LOVELACE_VAL + 1) * 10**9, 0)),
    )
    assert e.label == "TxSizeLinear"
