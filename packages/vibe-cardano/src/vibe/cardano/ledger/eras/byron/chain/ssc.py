"""``Cardano.Chain.Ssc``: the deprecated shared-seed payload and proof, checked and dropped.

Haskell keeps nothing of them (``SscPayload``/``SscProof`` are unit types)
but checks their structure. Haskell
(vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Ssc.hs):
``dropSscPayload`` (:76-95): a list whose length is matched against the tag
(0 commitments, 1 openings, 2 shares: 3 items; 3 certificates: 2 items);
``dropSscProof`` (:169-188): the same tags over byte strings;
``dropCommitmentsMap``/``dropSignedCommitment``/``dropCommitment``/
``dropSecretProof`` (:194-217), ``dropOpeningsMap`` (:223-224),
``dropSharesMap``/``dropInnerSharesMap`` (:230-234),
``dropVssCertificatesMap``/``dropVssCertificate`` (:240-253).
"""

from __future__ import annotations

from vibe.cardano.binary.decoder import enforce_size, match_size
from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag
from vibe.cardano.ledger.eras.byron.binary import (
    drop_bytes,
    drop_list,
    drop_map,
    drop_set,
    drop_triple,
    drop_word64,
)

__all__ = ["drop_ssc_payload", "drop_ssc_proof"]


def _drop_vss_certificate(d: Decoder) -> None:
    enforce_size(d, "VssCertificate", 4)
    drop_bytes(d)  # AsBinary VssVerificationKey
    drop_word64(d)  # EpochNumber
    drop_bytes(d)  # Signature (AsBinary VssVerificationKey, EpochNumber)
    drop_bytes(d)  # VerificationKey


def _drop_vss_certificates_map(d: Decoder) -> None:
    drop_set(d, _drop_vss_certificate)


def _drop_secret_proof(d: Decoder) -> None:
    enforce_size(d, "SecretProof", 4)
    drop_bytes(d)  # Scrape.ExtraGen
    drop_bytes(d)  # Scrape.Proof
    drop_bytes(d)  # Scrape.ParallelProofs
    drop_list(d, drop_bytes)  # [Scrape.Commitment]


def _drop_commitment(d: Decoder) -> None:
    enforce_size(d, "Commitment", 2)
    drop_map(d, drop_bytes, lambda d: drop_list(d, drop_bytes))
    _drop_secret_proof(d)


def _drop_signed_commitment(d: Decoder) -> None:
    drop_triple(d, drop_bytes, _drop_commitment, drop_bytes)


def _drop_commitments_map(d: Decoder) -> None:
    drop_set(d, _drop_signed_commitment)


def _drop_openings_map(d: Decoder) -> None:
    drop_map(d, drop_bytes, drop_bytes)


def _drop_inner_shares_map(d: Decoder) -> None:
    drop_map(d, drop_bytes, lambda d: drop_list(d, drop_bytes))


def _drop_shares_map(d: Decoder) -> None:
    drop_map(d, drop_bytes, _drop_inner_shares_map)


def drop_ssc_payload(d: Decoder) -> None:
    """``dropSscPayload`` (Ssc.hs:76-95)."""
    actual = d.decode_list_len()
    tag = d.decode_word8()
    if tag == 0:
        match_size("CommitmentsPayload", 3, actual)
        _drop_commitments_map(d)
        _drop_vss_certificates_map(d)
    elif tag == 1:
        match_size("OpeningsPayload", 3, actual)
        _drop_openings_map(d)
        _drop_vss_certificates_map(d)
    elif tag == 2:
        match_size("SharesPayload", 3, actual)
        _drop_shares_map(d)
        _drop_vss_certificates_map(d)
    elif tag == 3:
        match_size("CertificatesPayload", 2, actual)
        _drop_vss_certificates_map(d)
    else:
        raise DecoderErrorUnknownTag("SscPayload", tag)


def drop_ssc_proof(d: Decoder) -> None:
    """``dropSscProof`` (Ssc.hs:169-188)."""
    actual = d.decode_list_len()
    tag = d.decode_word8()
    if tag in (0, 1, 2):
        label = ("CommitmentsProof", "OpeningsProof", "SharesProof")[tag]
        match_size(label, 3, actual)
        drop_bytes(d)
        drop_bytes(d)
    elif tag == 3:
        match_size("CertificatesProof", 2, actual)
        drop_bytes(d)
    else:
        raise DecoderErrorUnknownTag("SscProof", tag)
