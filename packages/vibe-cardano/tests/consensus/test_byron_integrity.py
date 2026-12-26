"""Byron block integrity (m7.3.8d): ``verifyBlockIntegrity`` and ``blockMatchesHeader``.

Evidence, in order of strength:

* Haskell-written blocks, all ``True``: ``exampleBlock`` and ``exampleEBB`` in
  the ouroboros-consensus goldens (``golden/byron/{disk,ByronNodeToNodeVersion2,
  QueryVersion3/ByronNodeToClientVersion1}``, ``golden/cardano/disk``), forged
  with ``CC.dummyConfig`` (Examples.hs:88-121): protocol magic 55550001
  (cardano-ledger eras/byron/crypto/testlib/Test/Cardano/Crypto/Dummy.hs:28-29)
  and ``kEpochSlots dummyK`` = 100 (eras/byron/ledger/impl/testlib/Test/Cardano/Chain/Genesis/Dummy.hs:67-71);
  and every Byron block cardano-node 11.2.4 wrote for preprod (one EBB, 45 main
  blocks, ``tests/fixtures/haskell-db/preprod/immutable``) under the preprod
  Byron genesis (magic 1, k 2160).
* The cardano-ledger ``block/Header`` golden's proof is ``mkProof exampleBody``
  (``mkHeaderExplicit``, cardano-ledger
  eras/byron/ledger/impl/src/Cardano/Chain/Block/Header.hs:231-253): its body
  (``block/Body``: one transaction, four delegation certificates, an update
  proposal and a vote) matches it. (Its signature is not evidence: the
  example keys are arbitrary 128-byte ``xprv`` strings,
  eras/byron/crypto/testlib/Test/Cardano/Crypto/Example.hs:79-83.)
* Mutations of those blocks, each with the verdict Haskell's code gives
  (derived in :mod:`vibe.cardano.consensus.byron.integrity`'s docstring):
  :func:`rows`. The live ``block_integrity`` op does not take Byron yet
  (e4: "a Byron block has no Shelley body hash"), so the oracle test skips
  naming VNODE-747.
* Haskell's own ``blockMatchesHeader`` (ouroboros-consensus 5.5.0.0, the
  hard fork combinator's over Byron's ``abobMatchesBody``) on every row's
  header and block, from the pinned ``blockfetch-client-traces`` image
  (``tests/fixtures/haskell-db/byron-matches-header-blockfetch.json``,
  capture_byron_matches_header.py): it agrees with each row's derived
  ``matches_header`` and with ours, including Merkle roots of 2 to 17
  distinct transactions and a root with the children swapped.
* ``prop_detectCorruption_RegularBlock``
  (ouroboros-consensus-cardano/test/byron-test/Test/Consensus/Byron/Serialisation.hs:84-90;
  ``detectCorruption``/``applyCorruption``,
  ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Corruption.hs:29-84),
  run exhaustively: every byte of a block plus one. A corruption that still
  decodes must fail the check, except in the fields no signature or proof
  covers (the delegation certificate's epoch, issuer key and signature, the
  delegate key's chain code, the SSC payload), where it must pass.
* ``powerOfTwo``'s doc examples (Merkle.hs:164-168) and ``mkMerkleTree'``'s
  splits; planted mutants of the port, each caught.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.byron import integrity as bi
from vibe.cardano.consensus.byron import serialisation as bs
from vibe.cardano.crypto.dsign import SigDSIGN, VerKeyDSIGN, ed25519_verify
from vibe.cardano.ledger.eras.byron import binary as bb
from vibe.cardano.ledger.eras.byron import signing as sg
from vibe.cardano.ledger.eras.byron.chain import merkle
from vibe.cardano.ledger.eras.byron.chain.block import validation
from vibe.cardano.ledger.eras.byron.chain.block.block import ABlock
from vibe.cardano.ledger.eras.byron.chain.block.body import decode_body
from vibe.cardano.ledger.eras.byron.chain.block.header import AHeader, decode_a_header
from vibe.cardano.ledger.eras.byron.chain.merkle import (
    empty_hash,
    merkle_root_decoded,
    mk_leaf_decoded,
    mk_root,
    power_of_two,
)

REPO = Path(__file__).resolve().parents[4]
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
LEDGER_GOLDEN = REPO / "vendor/cardano-ledger/eras/byron/ledger/impl/golden/cbor"
PREPROD = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preprod/immutable"
PREPROD_GENESIS = REPO / "tests/conformance/vectors/node/configs/preprod/byron-genesis.json"

needs_goldens = pytest.mark.skipif(
    not (GOLDEN / "byron/disk").is_dir() or not LEDGER_GOLDEN.is_dir(),
    reason="vendor/ouroboros-consensus or vendor/cardano-ledger is not checked out",
)

#: ``CC.dummyConfig``: ``ProtocolMagicId 55550001``, ``kEpochSlots (BlockCount 10)``.
EXAMPLE = bi.ByronBlockConfig(55550001, 100)

CARD = "VNODE-747"


def _decode(raw: bytes, epoch_slots: int) -> bs.ByronBlock:
    cfg = bs.ByronCodecConfig(epoch_slots)
    return decode_full(Version(0), "ByronBlock", lambda d: bs.decode_byron_block(cfg, d), raw)


@dataclass(frozen=True, slots=True)
class Verdict:
    """What Haskell's four functions give for one block."""

    matches_header: bool
    header_signature: bool
    header_integrity: bool
    integrity: bool


def _ours(cfg: bi.ByronBlockConfig, blk: bs.ByronBlock) -> Verdict:
    hdr = bs.get_header(blk)
    return Verdict(
        bs.block_matches_header(hdr, blk),
        bi.verify_header_signature(cfg, hdr),
        bi.verify_header_integrity(cfg, hdr),
        bi.verify_block_integrity(cfg, blk),
    )


INTACT = Verdict(True, True, True, True)
BAD_SIGNATURE = Verdict(True, False, False, False)
BAD_MAGIC = Verdict(True, True, False, False)
BAD_BODY = Verdict(False, True, True, False)
BAD_PROOF = Verdict(False, False, False, False)


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------


def preprod_blocks() -> list[bytes]:
    """The Haskell-written preprod Byron blocks, cut at their secondary-index
    offsets (56-byte entries, the block offset a big-endian Word64 first).
    """
    out = []
    for c in range(4):
        chunk = (PREPROD / f"{c:05d}.chunk").read_bytes()
        sec = (PREPROD / f"{c:05d}.secondary").read_bytes()
        starts = [int.from_bytes(sec[i : i + 8], "big") for i in range(0, len(sec), 56)]
        out += [chunk[s:e] for s, e in zip(starts, [*starts[1:], len(chunk)], strict=True)]
    return out


def preprod_config() -> bi.ByronBlockConfig:
    from vibe.cardano.node.protocol.byron import read_genesis

    genesis, _ = read_genesis(str(PREPROD_GENESIS), None)
    return bi.byron_block_config(genesis)


def _golden(path: str) -> bytes:
    return (GOLDEN / path).read_bytes()


@dataclass(frozen=True, slots=True)
class Layout:
    """Byte offsets of a main block's fields in its disk bytes ``[1, block]``.

    The header is at 3 (``byronBinaryBlockInfo``'s ``headerOffset``): ``0x85``,
    the magic, the previous hash, the proof, the ``0x84`` of the consensus
    data, the slot, the genesis key, the difficulty, the block signature
    ``[2, [certificate, signature]]``, the extra data. The block ends with
    the delegation payload, the update payload and ``[{}]``.
    """

    magic: int
    prev_hash: int
    proof: int
    slot: int
    genesis_key: int
    difficulty: int
    cert_epoch: int
    cert_issuer: int
    cert_delegate: int
    cert_signature: int
    block_signature: int
    extra: int
    header_end: int
    ssc: tuple[int, int]
    dlg: int
    update: int


def layout(raw: bytes, blk: bs.ByronBlock) -> Layout:
    assert isinstance(blk.raw, ABlock)
    h = blk.raw.header
    cert = h.signature.delegation_certificate
    o = 3
    assert raw[o] == 0x85
    magic = o + 1
    prev = magic + len(h.protocol_magic_id_bytes)
    proof = prev + len(h.prev_hash_bytes)
    assert raw[proof + len(h.proof_bytes)] == 0x84
    slot = proof + len(h.proof_bytes) + 1
    gk = slot + len(h.slot_bytes)
    diff = gk + 66
    sig = diff + len(h.difficulty_bytes)
    assert raw[sig : sig + 3] == b"\x82\x02\x82"
    cert_off = sig + 3
    assert raw[cert_off : cert_off + len(cert.annotation)] == cert.annotation
    epoch = cert_off + 1
    issuer = epoch + len(cert.epoch_bytes)
    delegate = issuer + 66
    cert_sig = delegate + 66
    block_sig = cert_off + len(cert.annotation)
    extra = block_sig + 66
    end = extra + len(h.extra_annotation)
    assert raw[3:end] == h.annotation
    b = blk.raw.body
    tail = b.dlg_payload.annotation + b.update_payload.annotation + b"\x81\xa0"
    assert raw.endswith(tail)
    dlg = len(raw) - len(tail)
    txs = b"".join(a.annotation for a in b.tx_payload)
    tx_payload_len = 2 + len(txs)  # an indefinite list at byronProtVer
    ssc_start = end + 1 + tx_payload_len
    return Layout(
        magic,
        prev,
        proof,
        slot,
        gk + 2,
        diff,
        epoch,
        issuer + 2,
        delegate + 2,
        cert_sig + 2,
        block_sig + 2,
        extra,
        end,
        (ssc_start, dlg),
        dlg,
        dlg + len(b.dlg_payload.annotation),
    )


def _flip(raw: bytes, at: int, delta: int = 1) -> bytes:
    """``applyCorruption``: the byte at ``at`` plus one (mod 256)."""
    out = bytearray(raw)
    out[at] = (out[at] + delta) % 256
    return bytes(out)


def _splice(raw: bytes, at: int, old: bytes, new: bytes) -> bytes:
    assert raw[at : at + len(old)] == old
    return raw[:at] + new + raw[at + len(old) :]


def _swap_body(a: bytes, a_blk: bs.ByronBlock, b: bytes, b_blk: bs.ByronBlock) -> bytes:
    """``[1, [header of a, body and extra of b]]``."""
    la, lb = layout(a, a_blk), layout(b, b_blk)
    return b"\x82\x01\x83" + a[3 : la.header_end] + b[lb.header_end :]


def _with_txs(raw: bytes, blk: bs.ByronBlock, k: int) -> bytes:
    """``exampleBlock`` with its one transaction repeated ``k`` times and the header's
    ``TxProof`` rewritten to our :func:`recover_tx_proof` of the new payload.

    The signature no longer covers the proof, so the signature checks fail;
    ``matches_header`` (the multi-leaf Merkle root) is Haskell's own
    ``blockMatchesHeader`` verdict, measured (:data:`MATCHES_FIXTURE`).
    """
    assert isinstance(blk.raw, ABlock)
    lay = layout(raw, blk)
    aux = blk.raw.body.tx_payload[0]
    payload_at = lay.header_end + 1
    new_txs = b"\x9f" + aux.annotation * k + b"\xff"
    out = _splice(raw, payload_at, b"\x9f" + aux.annotation + b"\xff", new_txs)
    old = blk.raw.header.proof.utxo
    want = validation.recover_tx_proof((aux,) * k)
    assert k < 24 and old.number == 1
    old_enc = b"\x83\x01\x58\x20" + old.root + b"\x58\x20" + old.witnesses_hash
    new_enc = bytes([0x83, k]) + b"\x58\x20" + want.root + b"\x58\x20" + want.witnesses_hash
    return _splice(out, lay.proof + 1, old_enc, new_enc)


def _swapped_root(items: list[bytes]) -> bytes:
    """A wrong Merkle root: :func:`merkle_root_decoded` with each branch's children swapped."""
    if len(items) == 1:
        return mk_leaf_decoded(items[0])
    i = power_of_two(len(items))
    return mk_root(_swapped_root(items[i:]), _swapped_root(items[:i]))


def _distinct_txs(
    raw: bytes, blk: bs.ByronBlock, k: int, root: Callable[[list[bytes]], bytes]
) -> bytes:
    """``exampleBlock`` with ``k`` distinct transactions and the header's ``TxProof``
    set to ``[k, root of the k transactions, witnesses hash]``.

    Copy ``j`` is the example transaction with byte 5 of its input's transaction
    id plus ``j``, so every Merkle leaf differs and a wrong split or child
    order changes the root. With ``root = merkle_root_decoded`` the body
    matches the header in Haskell (:data:`MATCHES_FIXTURE`); with
    :func:`_swapped_root` it does not.
    """
    assert isinstance(blk.raw, ABlock)
    lay = layout(raw, blk)
    aux = blk.raw.body.tx_payload[0]
    a = aux.annotation
    at = a.index(b"\x58\x20") + 2 + 5  # inside the input's tag-24 ``(TxId, Word16)``
    copies = [a[:at] + bytes([(a[at] + j) % 256]) + a[at + 1 :] for j in range(k)]
    out = _splice(
        raw, lay.header_end + 1, b"\x9f" + a + b"\xff", b"\x9f" + b"".join(copies) + b"\xff"
    )
    auxes = _decode(out, EXAMPLE.epoch_slots).raw.body.tx_payload  # type: ignore[union-attr]
    assert len({x.tx_bytes for x in auxes}) == k
    want_root = root([x.tx_bytes for x in auxes])
    wits = hashlib.blake2b(validation.recover_hashed_bytes(auxes), digest_size=32).digest()
    old = blk.raw.header.proof.utxo
    assert k < 24 and old.number == 1
    old_enc = b"\x83\x01\x58\x20" + old.root + b"\x58\x20" + old.witnesses_hash
    new_enc = bytes([0x83, k]) + b"\x58\x20" + want_root + b"\x58\x20" + wits
    return _splice(out, lay.proof + 1, old_enc, new_enc)


def ledger_golden_block() -> bytes:
    """``[1, [block/Header, block/Body, [{}]]]`` of the cardano-ledger goldens."""
    from vibe.tools.conformance.golden import golden_case

    def g(case: str) -> bytes:
        return golden_case(f"byron-ledger/cbor/block/{case}", REPO).data

    return b"\x82\x01\x83" + g("Header") + g("Body") + b"\x81\xa0"


#: ``[3, set()]``: the preprod blocks' SSC payload (an empty ``CertificatesPayload``).
SSC_EMPTY_CERTS = bytes.fromhex("8203d9010280")
#: ``[1, {}, set()]``: an empty ``OpeningsPayload``.
SSC_OPENINGS = bytes.fromhex("8301a0d9010280")
#: ``[3, set([[h'00', 0, h'00', h'00']])]``: one (structurally checked) VSS certificate.
SSC_ONE_CERT = bytes.fromhex("8203d90102818441000041004100")


@dataclass(frozen=True, slots=True)
class Row:
    """One block for the check: the disk bytes, the config, and Haskell's verdict
    (``None`` where only the oracle would answer; no row is such now).
    """

    name: str
    raw: bytes
    protocol_magic: int
    epoch_slots: int
    expected: Verdict | None

    @property
    def config(self) -> bi.ByronBlockConfig:
        return bi.ByronBlockConfig(self.protocol_magic, self.epoch_slots)


def rows() -> list[Row]:
    """The mutation rows (see the module docstring); every expected verdict is
    derived from Haskell's code, cited in :mod:`vibe.cardano.consensus.byron.integrity`.
    """
    pp = preprod_config()
    m, es = pp.protocol_magic_id, pp.epoch_slots
    blocks = preprod_blocks()
    ebb, b1, b2, b3, b4 = blocks[0], blocks[1], blocks[2], blocks[3], blocks[4]
    d1, d2, d3, d4 = (_decode(b, es) for b in (b1, b2, b3, b4))
    l1, l2 = layout(b1, d1), layout(b2, d2)
    assert isinstance(d1.raw, ABlock) and isinstance(d2.raw, ABlock)
    h1 = d1.raw.header
    out = [
        Row("preprod/ebb", ebb, m, es, INTACT),
        Row("preprod/1", b1, m, es, INTACT),
        Row("preprod/2-update", b2, m, es, INTACT),
        # The signed bytes (recoverSignedBytes) and the signature.
        Row("preprod/1/block-signature", _flip(b1, l1.block_signature + 5), m, es, BAD_SIGNATURE),
        Row("preprod/1/prev-hash", _flip(b1, l1.prev_hash + 7), m, es, BAD_SIGNATURE),
        Row("preprod/1/slot", _flip(b1, l1.slot + len(h1.slot_bytes) - 1), m, es, BAD_SIGNATURE),
        Row(
            "preprod/1/difficulty",
            _flip(b1, l1.difficulty + len(h1.difficulty_bytes) - 1, -1),
            m,
            es,
            BAD_SIGNATURE,
        ),
        Row("preprod/1/extra-data", _flip(b1, l1.header_end - 3), m, es, BAD_SIGNATURE),
        # The proof is signed and compared with the body.
        Row(
            "preprod/1/proof-delegation",
            _flip(b1, l1.proof + h1.proof_bytes.index(h1.proof.delegation) + 3),
            m,
            es,
            BAD_PROOF,
        ),
        Row(
            "preprod/1/proof-tx-root",
            _flip(b1, l1.proof + h1.proof_bytes.index(h1.proof.utxo.root) + 3),
            m,
            es,
            BAD_PROOF,
        ),
        # The sign tag: the header's genesis key, all 64 bytes, and the config's magic.
        Row("preprod/1/genesis-key", _flip(b1, l1.genesis_key + 3), m, es, BAD_SIGNATURE),
        Row(
            "preprod/1/genesis-key-chain-code",
            _flip(b1, l1.genesis_key + 40),
            m,
            es,
            BAD_SIGNATURE,
        ),
        Row("preprod/1/config-magic", b1, m + 1, es, BAD_SIGNATURE),
        # The header's magic is not signed: only verifyHeaderIntegrity compares it.
        Row("preprod/1/header-magic", _flip(b1, l1.magic), m, es, BAD_MAGIC),
        # The verifying key: delegateVK's public key half; its chain code is unused.
        Row("preprod/1/delegate-vk", _flip(b1, l1.cert_delegate + 3), m, es, BAD_SIGNATURE),
        Row("preprod/1/delegate-vk-chain-code", _flip(b1, l1.cert_delegate + 40), m, es, INTACT),
        # The certificate itself is not checked here (the Byron ledger's job).
        Row("preprod/1/cert-issuer-vk", _flip(b1, l1.cert_issuer + 3), m, es, INTACT),
        Row("preprod/1/cert-signature", _flip(b1, l1.cert_signature + 3), m, es, INTACT),
        Row("preprod/1/cert-epoch", _flip(b1, l1.cert_epoch), m, es, INTACT),
        # The body: the update payload by its annotation's hash. (At
        # byronProtVer the payload lists are indefinite only, so a definite
        # re-encoding of an empty payload does not decode.)
        Row(
            "preprod/2/update-vote-signature",
            _flip(b2, l2.update + len(d2.raw.body.update_payload.annotation) - 10),
            m,
            es,
            BAD_BODY,
        ),
        # The SSC payload is not compared: another payload that decodes (an
        # empty OpeningsPayload, a certificates payload with one VSS
        # certificate, dropSscPayload, Ssc.hs:76-95) leaves the block intact.
        Row(
            "preprod/1/ssc-openings",
            _splice(b1, l1.ssc[0], SSC_EMPTY_CERTS, SSC_OPENINGS),
            m,
            es,
            INTACT,
        ),
        Row(
            "preprod/1/ssc-vss-certificate",
            _splice(b1, l1.ssc[0], SSC_EMPTY_CERTS, SSC_ONE_CERT),
            m,
            es,
            INTACT,
        ),
        # Swapped bodies: block 1's header over block 2's body (an update
        # payload) does not match; block 3's over block 4's (the same body
        # bytes) does.
        Row("preprod/1-over-2", _swap_body(b1, d1, b2, d2), m, es, BAD_BODY),
        Row("preprod/3-over-4", _swap_body(b3, d3, b4, d4), m, es, INTACT),
        # An EBB is always True once it decodes.
        Row("preprod/ebb/prev-hash", _flip(ebb, 10), m, es, INTACT),
        Row("preprod/ebb/body-proof", _flip(ebb, 45), m, es, INTACT),
        Row("preprod/ebb/config-magic", ebb, m + 1, es, INTACT),
    ]
    regular, eb = _golden("byron/disk/Block_regular"), _golden("byron/disk/Block_EBB")
    dr = _decode(regular, EXAMPLE.epoch_slots)
    assert isinstance(dr.raw, ABlock)
    aux = dr.raw.body.tx_payload[0]
    tx_at = regular.index(aux.tx_bytes)
    wit_at = regular.index(aux.witness_bytes)
    em, ees = EXAMPLE.protocol_magic_id, EXAMPLE.epoch_slots
    out += [
        Row("golden/regular", regular, em, ees, INTACT),
        Row("golden/ebb", eb, em, ees, INTACT),
        # tx and witness bytes: the Merkle root and the witnesses hash.
        Row("golden/regular/tx-input", _flip(regular, tx_at + 12), em, ees, BAD_BODY),
        Row(
            "golden/regular/witness-signature",
            _flip(regular, wit_at + len(aux.witness_bytes) - 5),
            em,
            ees,
            BAD_BODY,
        ),
    ]
    # The ledger goldens' header and body as a block (magic 7, 50 slots per
    # epoch): the proof is mkProof of the body, so it matches; the example
    # keys are arbitrary xprv bytes, so the signature does not verify.
    lg = ledger_golden_block()
    lb = _decode(lg, 50)
    assert isinstance(lb.raw, ABlock)
    body = lb.raw.body
    cert = body.dlg_payload.certificates[-1]
    proposal = body.update_payload.proposal
    assert proposal is not None
    unsigned = Verdict(True, False, False, False)
    out += [
        Row("ledger-golden", lg, 7, 50, unsigned),
        Row(
            "ledger-golden/dlg-cert-signature",
            _flip(lg, lg.rindex(cert.signature) + 9),
            7,
            50,
            BAD_PROOF,
        ),
        Row(
            "ledger-golden/dlg-cert-epoch",
            _flip(lg, lg.rindex(cert.annotation) + len(cert.epoch_bytes)),
            7,
            50,
            BAD_PROOF,
        ),
        Row(
            "ledger-golden/update-proposal",
            _flip(lg, lg.rindex(proposal.annotation) + len(proposal.annotation) - 9),
            7,
            50,
            BAD_PROOF,
        ),
    ]
    # Multi-leaf Merkle roots (the header's TxProof rewritten, so the
    # signature fails): Haskell's blockMatchesHeader is True for our root
    # and False for a root with the children swapped (MATCHES_FIXTURE).
    out += [
        Row(f"golden/regular/txs-x{k}", _with_txs(regular, dr, k), em, ees, BAD_SIGNATURE)
        for k in (2, 3, 5, 8, 9)
    ]
    out += [
        Row(
            f"golden/regular/distinct-txs-x{k}",
            _distinct_txs(regular, dr, k, merkle_root_decoded),
            em,
            ees,
            BAD_SIGNATURE,
        )
        for k in (2, 3, 4, 5, 6, 7, 8, 9, 13, 17)
    ]
    out += [
        Row(
            f"golden/regular/distinct-txs-x{k}/children-swapped",
            _distinct_txs(regular, dr, k, _swapped_root),
            em,
            ees,
            BAD_PROOF,
        )
        for k in (2, 3, 5)
    ]
    return out


# ---------------------------------------------------------------------------
# Haskell-written blocks
# ---------------------------------------------------------------------------


@needs_goldens
@pytest.mark.parametrize(
    "path",
    [
        "byron/disk/Block_regular",
        "byron/disk/Block_EBB",
        "cardano/disk/Block_Byron_regular",
        "cardano/disk/Block_Byron_EBB",
    ],
)
def test_disk_goldens_are_intact(path: str) -> None:
    """``exampleBlock``/``exampleEBB`` under ``CC.dummyConfig``: Haskell forged them, so
    ``verifyBlockIntegrity`` is ``True``.
    """
    assert _ours(EXAMPLE, _decode(_golden(path), EXAMPLE.epoch_slots)) == INTACT


@needs_goldens
@pytest.mark.parametrize(
    "path",
    [
        "byron/ByronNodeToNodeVersion2/Block_regular",
        "byron/ByronNodeToNodeVersion2/Block_EBB",
        "byron/QueryVersion3/ByronNodeToClientVersion1/Block_regular",
        "byron/QueryVersion3/ByronNodeToClientVersion1/Block_EBB",
    ],
)
def test_wire_goldens_are_intact(path: str) -> None:
    cfg = bs.ByronCodecConfig(EXAMPLE.epoch_slots)
    blk = decode_full(
        Version(0), "Block", lambda d: bs.decode_byron_n2n_block(cfg, d), _golden(path)
    )
    assert _ours(EXAMPLE, blk) == INTACT


@needs_goldens
@pytest.mark.parametrize("label", ["regular", "EBB"])
def test_header_goldens_are_intact(label: str) -> None:
    """``exampleHeader``/``exampleEBBHeader``: ``verifyHeaderIntegrity`` is ``True``; with
    another config magic a regular header fails (the tag and the magic check).
    """
    cfg = bs.ByronCodecConfig(EXAMPLE.epoch_slots)
    hdr = decode_full(
        Version(0),
        "Header",
        lambda d: bs.decode_byron_n2n_header(cfg, d),
        _golden(f"byron/ByronNodeToNodeVersion2/Header_{label}"),
    )
    assert bi.verify_header_integrity(EXAMPLE, hdr)
    other = bi.ByronBlockConfig(EXAMPLE.protocol_magic_id + 1, EXAMPLE.epoch_slots)
    assert bi.verify_header_signature(other, hdr) is (label == "EBB")
    assert bi.verify_header_integrity(other, hdr) is (label == "EBB")


@needs_goldens
def test_ledger_golden_body_matches_its_header() -> None:
    """``mkHeaderExplicit`` puts ``mkProof exampleBody`` in the ``block/Header`` golden
    (Header.hs:231-253; Block/CBOR.hs:265-285, 315-318): ``validateHeaderMatchesBody``
    over the decoded ``block/Body`` golden is ``Right ()``. The body has a
    transaction, four delegation certificates, an update proposal and a vote.
    """
    from vibe.tools.conformance.golden import golden_case

    def g(case: str) -> bytes:
        return golden_case(f"byron-ledger/cbor/block/{case}", REPO).data

    hdr = decode_full(bb.BYRON_PROT_VER, "Header", lambda d: decode_a_header(d, 50), g("Header"))
    body = decode_full(bb.BYRON_PROT_VER, "Body", decode_body, g("Body"))
    assert len(body.tx_payload) == 1 and len(body.dlg_payload.certificates) == 4
    assert body.update_payload.proposal is not None and len(body.update_payload.votes) == 1
    assert validation.validate_header_matches_body(hdr, body) is None


def test_preprod_blocks_are_intact() -> None:
    """Every Byron block cardano-node 11.2.4 wrote for preprod passes under the preprod genesis."""
    cfg = preprod_config()
    assert cfg == bi.ByronBlockConfig(1, 21600)
    blocks = [_decode(raw, cfg.epoch_slots) for raw in preprod_blocks()]
    assert len(blocks) == 46
    assert sum(b.is_ebb for b in blocks) == 1
    assert all(_ours(cfg, b) == INTACT for b in blocks)


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


def _disagreements(row_list: list[Row]) -> list[tuple[str, Verdict, Verdict | None]]:
    bad: list[tuple[str, Verdict, Verdict | None]] = []
    for r in row_list:
        if r.expected is None:
            continue
        try:
            got = _ours(r.config, _decode(r.raw, r.epoch_slots))
        except RecursionError:
            got = Verdict(False, False, False, False)
            bad.append((r.name, got, r.expected))
            continue
        if got != r.expected:
            bad.append((r.name, got, r.expected))
    return bad


@needs_goldens
def test_mutations_give_haskells_verdict() -> None:
    row_list = rows()
    assert len(row_list) == 53
    assert not _disagreements(row_list)


@needs_goldens
def test_mixed_pairs_do_not_match() -> None:
    """``abobMatchesBody``: a main header with an EBB, or an EBB header with a main
    block, is ``False`` (Common.hs:153-154).
    """
    regular = _decode(_golden("byron/disk/Block_regular"), 100)
    ebb = _decode(_golden("byron/disk/Block_EBB"), 100)
    assert bs.block_matches_header(bs.get_header(ebb), ebb)
    assert not bs.block_matches_header(bs.get_header(regular), ebb)
    assert not bs.block_matches_header(bs.get_header(ebb), regular)


def _unsigned_regions(raw: bytes, blk: bs.ByronBlock) -> list[range]:
    """The bytes no signature or proof covers, where a corruption leaves the block intact."""
    lay = layout(raw, blk)
    return [
        range(lay.cert_epoch, lay.cert_issuer - 2),
        range(lay.cert_issuer, lay.cert_issuer + 64),
        range(lay.cert_delegate + 32, lay.cert_delegate + 64),
        range(lay.cert_signature, lay.cert_signature + 64),
        range(*lay.ssc),
    ]


def _corruptions(raw: bytes, cfg: bi.ByronBlockConfig) -> tuple[set[int], set[int]]:
    """``detectCorruption`` at every offset: the offsets that decode and pass, and
    those that decode and fail (the rest fail to decode or leave bytes).
    """
    passed, failed = set(), set()
    for at in range(len(raw)):
        try:
            blk = _decode(_flip(raw, at), cfg.epoch_slots)
        except Exception:
            continue
        (passed if bi.verify_block_integrity(cfg, blk) else failed).add(at)
    return passed, failed


@needs_goldens
@pytest.mark.parametrize("which", ["golden", "preprod/1", "preprod/2"])
def test_detect_corruption_exhaustively(which: str) -> None:
    """``prop_detectCorruption_RegularBlock`` at every offset of a regular block: a
    corruption that decodes is caught unless it lies in an unsigned field;
    every byte-string byte of the unsigned keys and signatures passes.
    """
    if which == "golden":
        raw, cfg = _golden("byron/disk/Block_regular"), EXAMPLE
    else:
        cfg = preprod_config()
        raw = preprod_blocks()[int(which.split("/")[1])]
    blk = _decode(raw, cfg.epoch_slots)
    passed, failed = _corruptions(raw, cfg)
    regions = _unsigned_regions(raw, blk)
    assert all(any(at in r for r in regions) for at in passed), sorted(passed)[:10]
    for r in regions[1:4]:
        assert set(r) <= passed
    assert failed


# ---------------------------------------------------------------------------
# The Merkle root
# ---------------------------------------------------------------------------


def test_power_of_two_doc_examples() -> None:
    """``powerOfTwo 64 == 32``, ``powerOfTwo 65 == 64`` (Merkle.hs:164-168), and the
    largest power of two below ``n`` in general.
    """
    assert power_of_two(64) == 32
    assert power_of_two(65) == 64
    for n in range(2, 300):
        p = power_of_two(n)
        assert p < n <= 2 * p and p & (p - 1) == 0


def test_merkle_splits() -> None:
    """``mkMerkleTree'``: ``go len xs`` splits at ``powerOfTwo len`` (Merkle.hs:150-161)."""
    leaves = [bytes([i]) for i in range(5)]
    lf = [mk_leaf_decoded(x) for x in leaves]
    assert merkle_root_decoded([]) == empty_hash()
    assert merkle_root_decoded(leaves[:1]) == lf[0]
    assert merkle_root_decoded(leaves[:3]) == mk_root(mk_root(lf[0], lf[1]), lf[2])
    assert merkle_root_decoded(leaves) == mk_root(
        mk_root(mk_root(lf[0], lf[1]), mk_root(lf[2], lf[3])), lf[4]
    )


# ---------------------------------------------------------------------------
# blockMatchesHeader of every row (measured with ouroboros-consensus's own)
# ---------------------------------------------------------------------------

#: Haskell's ``blockMatchesHeader`` of every row, from the pinned
#: ``blockfetch-client-traces`` image's ``golden`` mode
#: (capture_byron_matches_header.py).
MATCHES_FIXTURE = PREPROD.parent.parent / "byron-matches-header-blockfetch.json"


def _matches_disagreements() -> list[str]:
    """The rows whose bytes or ``block_matches_header`` differ from what Haskell judged."""
    cases = json.loads(MATCHES_FIXTURE.read_text())["cases"]
    by_name = {r.name: r for r in rows()}
    wrong = []
    for c in cases:
        r = by_name.get(c["case"])
        if r is None or hashlib.sha256(r.raw).hexdigest() != c["block_sha256"]:
            wrong.append(c["case"])
            continue
        blk = _decode(r.raw, r.epoch_slots)
        if bs.block_matches_header(bs.get_header(blk), blk) is not c["haskell"]:
            wrong.append(c["case"])
    return wrong


@needs_goldens
def test_block_matches_header_of_every_row_is_haskells() -> None:
    """Each row's ``block_matches_header`` is the one ouroboros-consensus 5.5.0.0 gives
    (``blockMatchesHeader`` of the hard fork combinator, Byron's ``abobMatchesBody``),
    and so is each row's derived ``matches_header``: the multi-leaf Merkle roots
    (2 to 17 distinct transactions) included, and a root with the children
    swapped rejected.
    """
    from vibe.tools.oracle.blockfetch_client_traces import is_pinned

    meta = json.loads(MATCHES_FIXTURE.read_text())
    assert is_pinned(meta["image_id"])
    row_list = rows()
    assert [c["case"] for c in meta["cases"]] == [r.name for r in row_list]
    derived = {r.name: r.expected.matches_header for r in row_list if r.expected is not None}
    assert {c["case"]: c["haskell"] for c in meta["cases"]} == derived
    assert _matches_disagreements() == []


# ---------------------------------------------------------------------------
# CC.verify on Ed25519 edge cases (measured with the 11.2.4 db-analyser)
# ---------------------------------------------------------------------------

DSIGN_FIXTURE = PREPROD.parent / "byron-dsign-db-analyser.json"
#: db-analyser outcomes that mean the block's signature verified: PBFT checks
#: the signature before the issuer's delegation (Protocol/PBFT.hs:338-363).
SIGNATURE_ACCEPTED = {"applied", "PBftNotGenesisDelegate"}


def dsign_block(raw: bytes, key: bytes, sig: bytes) -> bytes:
    """``raw`` with its delegate key's public half and its block signature replaced."""
    lay = layout(raw, _decode(raw, 21600))
    out = bytearray(raw)
    out[lay.cert_delegate : lay.cert_delegate + 32] = key
    out[lay.block_signature : lay.block_signature + 64] = sig
    return bytes(out)


def _dsign_disagreements() -> list[str]:
    """The db-analyser cases on which our signature verdict differs from Haskell's."""
    cases = json.loads(DSIGN_FIXTURE.read_text())["cases"]
    raw, cfg = preprod_blocks()[1], preprod_config()
    wrong = []
    for c in cases:
        blk = _decode(
            dsign_block(raw, bytes.fromhex(c["delegate_vk_key"]), bytes.fromhex(c["signature"])),
            21600,
        )
        ok = c["haskell"] in SIGNATURE_ACCEPTED
        if _ours(cfg, blk) != Verdict(True, ok, ok, ok):
            wrong.append(c["case"])
    return wrong


def test_signature_edge_cases_match_db_analyser() -> None:
    """Each crafted delegate key and signature gets the 11.2.4 node's verdict.

    The cases (capture_byron_dsign_db_analyser.py) cover ``S + L`` (also under a
    key whose decoding takes the ``sqrt(-1)`` root), ``S + 2L``, keys of order
    1, 2, 4 and 8 (the order-4 one also non-canonical, so the hash is over the
    key bytes as given), a mixed-order key, non-canonical ``R`` and a
    cofactored-only solution; eleven of them are accepted by Haskell and
    rejected by libsodium.
    """
    meta = json.loads(DSIGN_FIXTURE.read_text())
    assert meta["image"] == "vibe-node/haskell-oracle:11.2.4"
    assert len(meta["cases"]) == 19
    accepted = {c["case"] for c in meta["cases"] if c["haskell"] in SIGNATURE_ACCEPTED}
    assert accepted == {
        "honest",
        "s-plus-l",
        "a-identity",
        "a-identity-s-l",
        "a-identity-noncanonical",
        "a-identity-negative-zero",
        "a-order8",
        "s-plus-l-sqrt-m1-key",
        "a-order2",
        "a-order4",
        "a-order4-noncanonical",
        "a-mixed-order",
        "a-mixed-order-s-plus-l",
    }
    assert _dsign_disagreements() == []


# ---------------------------------------------------------------------------
# Planted mutants
# ---------------------------------------------------------------------------


def _evidence_fails() -> bool:
    """Do the goldens, the preprod blocks, the rows or the Merkle checks disagree?"""
    try:
        test_power_of_two_doc_examples()
        test_merkle_splits()
    except AssertionError:
        return True
    return bool(_disagreements(rows()) or _dsign_disagreements() or _matches_disagreements())


def _mutant_header_magic_tag(cfg: bi.ByronBlockConfig, h: AHeader) -> bool:
    tag = bi.sign_tag_block(h.protocol_magic_id, h.genesis_key)
    issuer = h.signature.delegation_certificate.delegate_vk
    return bi.verify_signature_raw(issuer, tag + bi.recover_signed_bytes(h), h.signature.signature)


def _mutant_delegate_tag(cfg: bi.ByronBlockConfig, h: AHeader) -> bool:
    issuer = h.signature.delegation_certificate.delegate_vk
    tag = bi.sign_tag_block(cfg.protocol_magic_id, issuer)
    return bi.verify_signature_raw(issuer, tag + bi.recover_signed_bytes(h), h.signature.signature)


def _mutant_s_unchecked(pk: bytes, msg: bytes, sig: bytes) -> bool:
    """``S`` reduced mod ``L`` whatever its top bits (Haskell rejects ``S + 2L``)."""
    a = sg._decode_lenient(pk)
    if a is None:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pk + msg).digest(), "little") % sg._L
    s = int.from_bytes(sig[32:], "little") % sg._L
    x, y, z, t = sg._mul(h, a)
    return sg._encode(sg._add(sg._mul(s, sg._BASE), (-x % sg._P, y, z, -t % sg._P))) == sig[:32]


def _mutant_cofactored(pk: bytes, msg: bytes, sig: bytes) -> bool:
    a, r = sg._decode_lenient(pk), sg._decode_lenient(sig[:32])
    if a is None or r is None or sig[63] & 0xE0:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + pk + msg).digest(), "little") % sg._L
    s = int.from_bytes(sig[32:], "little") % sg._L
    x, y, z, t = sg._add(sg._mul(h, a), r)
    lhs = sg._mul(8, sg._mul(s, sg._BASE))
    rhs = sg._mul(8, (x, y, z, t))
    return sg._encode(lhs) == sg._encode(rhs)


def _mutant_one_root(enc: bytes) -> Any:
    """Decoding without the second square root (``x * sqrt(-1)``)."""
    n = int.from_bytes(enc, "little")
    sign, y = n >> 255, (n & ((1 << 255) - 1)) % sg._P
    x2 = (y * y - 1) * pow(sg._D * y * y + 1, sg._P - 2, sg._P) % sg._P
    x = pow(x2, (sg._P + 3) // 8, sg._P)
    if (x * x - x2) % sg._P:
        return None
    if (x & 1) != sign:
        x = -x % sg._P
    return (x, y, 1, x * y % sg._P)


def _mutant_canonical_key_hash(pk: bytes, msg: bytes, sig: bytes) -> bool:
    """The hash over the key re-encoded (Haskell hashes the bytes as given)."""
    a = sg._decode_lenient(pk)
    if a is None or sig[63] & 0xE0:
        return False
    h = int.from_bytes(hashlib.sha512(sig[:32] + sg._encode(a) + msg).digest(), "little") % sg._L
    s = int.from_bytes(sig[32:], "little") % sg._L
    x, y, z, t = sg._mul(h, a)
    return sg._encode(sg._add(sg._mul(s, sg._BASE), (-x % sg._P, y, z, -t % sg._P))) == sig[:32]


MUTANTS: dict[str, tuple[Any, str, Callable[..., Any]]] = {
    "no-magic-check": (bi, "verify_header_integrity", bi.verify_header_signature),
    "header-magic-in-tag": (bi, "_verify_regular_signature", _mutant_header_magic_tag),
    "delegate-key-in-tag": (bi, "_verify_regular_signature", _mutant_delegate_tag),
    "power-of-two-off-by-one": (merkle, "power_of_two", lambda n: 1 << max(n.bit_length() - 2, 0)),
    "libsodium-only": (
        bi,
        "verify_signature_raw",
        lambda vk, data, sig: ed25519_verify(VerKeyDSIGN(vk[:32]), data, SigDSIGN(sig)),
    ),
    "s-not-range-checked": (sg, "_verify_lenient", _mutant_s_unchecked),
    "one-square-root": (sg, "_decode_lenient", _mutant_one_root),
    "canonical-key-hash": (sg, "_verify_lenient", _mutant_canonical_key_hash),
    "cofactored": (sg, "_verify_lenient", _mutant_cofactored),
    "merkle-node-tag": (
        merkle,
        "mk_root",
        lambda a, b: hashlib.blake2b(b"\x00" + a + b, digest_size=32).digest(),
    ),
    "witness-hash-unwrapped": (
        validation,
        "recover_hashed_bytes",
        lambda txs: b"".join(a.witness_bytes for a in txs),
    ),
}


@needs_goldens
@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_planted_mutants_are_caught(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not _evidence_fails()
    module, attr, fake = MUTANTS[name]
    monkeypatch.setattr(module, attr, fake)
    assert _evidence_fails()


# ---------------------------------------------------------------------------
# The live oracle (VNODE-747)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def oracle() -> Iterator[Any]:
    from vibe.tools.oracle import ledger

    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        o = ledger.SubprocessLedgerOracle()
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    yield o
    o.close()


def _request(row: Row) -> dict[str, object]:
    return {
        "op": "block_integrity",
        "block": row.raw.hex(),
        "slots_per_kes_period": 129600,
        "byron_epoch_slots": row.epoch_slots,
        "protocol_magic": row.protocol_magic,
    }


@pytest.mark.oracle
@needs_goldens
def test_rows_agree_with_the_oracle(oracle: Any) -> None:
    """Each row against Haskell's ``verifyBlockIntegrity`` and friends, live.

    The e4 ``block_integrity`` op refuses a Byron block; its Byron branch is
    specified for the oracle lane under VNODE-747 (inputs: the disk block,
    ``byron_epoch_slots``, ``protocol_magic``; outputs ``matches_header``,
    ``header_signature``, ``header_integrity``, ``integrity``).
    """
    row_list = rows()
    probe = oracle.request(_request(row_list[0]))
    if not probe.get("ok") or "header_integrity" not in probe:
        pytest.skip(f"the oracle's block_integrity has no Byron branch yet ({CARD}): {probe}")
    wrong = []
    for r in row_list:
        ans = oracle.request(_request(r))
        assert ans["ok"], (r.name, ans)
        theirs = Verdict(
            bool(ans["matches_header"]),
            bool(ans["header_signature"]),
            bool(ans["header_integrity"]),
            bool(ans["integrity"]),
        )
        ours = _ours(r.config, _decode(r.raw, r.epoch_slots))
        if ours != theirs or (r.expected is not None and r.expected != theirs):
            wrong.append((r.name, ours, theirs, r.expected))
    assert not wrong, json.dumps([str(w) for w in wrong[:5]])
