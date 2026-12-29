"""Byron block integrity: ``verifyHeaderSignature``, ``verifyHeaderIntegrity``, ``verifyBlockIntegrity``.

Byron's ``nodeCheckIntegrity`` (``verifyBlockIntegrity . getByronBlockConfig``),
the predicate the ImmutableDB and VolatileDB run on a block whose CRC does
not match its index entry. A regular block passes when its block signature
verifies, its header's protocol magic is the config's and its body matches
the header's proof. An EBB has no signature and its header stores no body
hash, so it always passes once it decodes.

What the block signature covers, and so what a corruption breaks:

* the signed bytes (``recoverSignedBytes``): the previous hash, the proof,
  the slot, the difficulty and the extra data;
* the sign tag: the header's genesis key (``headerGenesisKey``, all 64 bytes
  of the ``XPub``) and the config's protocol magic, not the header's;
* the verifying key: the delegation certificate's ``delegateVK`` (only its
  32-byte public key half; the chain code is not used).

Not covered: the certificate's epoch, its ``issuerVK`` and its own signature
(the certificate is checked by the Byron ledger, M7.4.27, not here); the
header's protocol magic is the one field outside the signature, so it is
compared with the config's separately. The body is covered by the proof:
the transactions (the Merkle root), the witnesses (their hash), the
delegation and update payloads (their hashes); the SSC payload is not.

Haskell (``BI`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Integrity.hs,
``BP`` = .../Byron/Ledger/PBFT.hs, ``BD`` = .../Byron/Crypto/DSIGN.hs,
``BC`` = .../Byron/Ledger/Config.hs, ``BN`` = .../Byron/Node.hs):

* ``verifyHeaderSignature`` (BI:22-35): ``PBftValidateBoundary`` is ``True``;
  ``PBftValidateRegular fields signed ctxt`` is ``isRight (verifySignedDSIGN
  ctxt pbftIssuer signed pbftSignature)``;
* ``validateView`` (BP:42-76): ``pbftIssuer = delegateVK (delegationCertificate
  (headerSignature h))``, ``pbftGenKey = headerGenesisKey h``, ``pbftSignature =
  signature (headerSignature h)``, ``signed = recoverSignedBytes epochSlots h``,
  ``ctxt = mkByronContextDSIGN cfg genKey = (byronProtocolMagicId cfg, genKey)``
  (BP:35-39);
* ``verifyDSIGN (magic, genKey) vk a sig`` (BD:108-111): ``verifySignatureRaw
  vk (signTag magic (SignBlock genKey) <> recoverBytes a) sig``, the
  ``SignBlock`` tag from ``HasSignTag (Annotated ToSign ByteString)`` (BD:60-61);
* ``verifyHeaderIntegrity`` (BI:45-56): the signature and, for a regular
  header, ``headerProtocolMagicId h == byronProtocolMagicId cfg``;
* ``verifyBlockIntegrity`` (BI:63-68): ``verifyHeaderIntegrity cfg (getHeader
  blk) && blockMatchesHeader hdr blk``;
* ``byronProtocolMagicId`` and ``byronEpochSlots`` (BC:59-66), from the genesis
  ``Config`` (``configProtocolMagicId = gdProtocolMagicId``,
  ``configEpochSlots = kEpochSlots . configK``, cardano-ledger
  eras/byron/ledger/impl/src/Cardano/Chain/Genesis/Config.hs:100-113);
* ``nodeCheckIntegrity = verifyBlockIntegrity . getByronBlockConfig`` (BN:333),
  dispatched per era by the hard fork combinator (vendor/ouroboros-consensus/
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs:31-41).

Created by m7.3.8d (byron-block-integrity). Both stores call it through
the one ``node_check_integrity`` (``consensus/hardfork/combinator/init_storage.py``),
with the config ``node/chain_db_open.py`` ``cardano_storage_config`` builds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from vibe.cardano.consensus.byron.serialisation import (
    ByronBlock,
    ByronHeader,
    block_matches_header,
    get_header,
)
from vibe.cardano.ledger.eras.byron.chain.block.header import AHeader, recover_signed_bytes
from vibe.cardano.ledger.eras.byron.signing import sign_tag_block, verify_signature_raw

__all__ = [
    "ByronBlockConfig",
    "byron_block_config",
    "verify_block_integrity",
    "verify_header_integrity",
    "verify_header_signature",
]


@dataclass(frozen=True, slots=True)
class ByronBlockConfig:
    """The two projections of ``BlockConfig ByronBlock`` the integrity check reads.

    Haskell's ``ByronConfig`` (BC:40-54) holds the whole genesis ``Config``;
    the check reads only ``byronProtocolMagicId`` and ``byronEpochSlots``
    (BC:59-66). (:class:`vibe.cardano.consensus.config.supports_node.ByronBlockConfig`
    is the part ``ConfigSupportsNode`` reads.)

    Attributes:
        protocol_magic_id: ``byronProtocolMagicId``, the genesis
            ``protocolConsts.protocolMagic`` (a ``Word32``).
        epoch_slots: ``byronEpochSlots``, ``10 * k`` (the same value as
            :class:`~vibe.cardano.consensus.byron.serialisation.ByronCodecConfig`'s).
    """

    protocol_magic_id: int
    epoch_slots: int

    def __post_init__(self) -> None:
        if not 0 <= self.protocol_magic_id < 1 << 32:
            raise ValueError(f"protocol magic {self.protocol_magic_id} is not a Word32")
        if not 0 < self.epoch_slots < 1 << 64:
            raise ValueError(f"epoch slots {self.epoch_slots} is not a positive Word64")


class _ByronGenesis(Protocol):
    @property
    def protocol_magic(self) -> int: ...

    @property
    def k(self) -> int: ...


def byron_block_config(genesis: _ByronGenesis) -> ByronBlockConfig:
    """The integrity config of a Byron genesis: ``gdProtocolMagicId`` and
    ``kEpochSlots gdK = 10 * k`` (Genesis/Config.hs:100-113).

    ``genesis`` is the node's parsed Byron genesis
    (:class:`vibe.cardano.node.protocol.byron.ByronGenesisData`) or anything with
    its ``protocol_magic`` and ``k``.
    """
    return ByronBlockConfig(genesis.protocol_magic, 10 * genesis.k)


def _verify_regular_signature(cfg: ByronBlockConfig, h: AHeader) -> bool:
    # validateView (BP:42-76), then verifyDSIGN (BD:108-111)
    issuer = h.signature.delegation_certificate.delegate_vk  # pbftIssuer
    gen_key = h.genesis_key  # pbftGenKey
    tag = sign_tag_block(cfg.protocol_magic_id, gen_key)
    return verify_signature_raw(issuer, tag + recover_signed_bytes(h), h.signature.signature)


def verify_header_signature(cfg: ByronBlockConfig, hdr: ByronHeader) -> bool:
    """``verifyHeaderSignature`` (BI:22-35): ``True`` for an EBB."""
    if not isinstance(hdr.raw, AHeader):
        return True
    return _verify_regular_signature(cfg, hdr.raw)


def verify_header_integrity(cfg: ByronBlockConfig, hdr: ByronHeader) -> bool:
    """``verifyHeaderIntegrity`` (BI:45-56): the signature and the header's protocol
    magic against the config's; ``True`` for an EBB.
    """
    if not verify_header_signature(cfg, hdr):
        return False
    if isinstance(hdr.raw, AHeader):
        return hdr.raw.protocol_magic_id == cfg.protocol_magic_id
    return True


def verify_block_integrity(cfg: ByronBlockConfig, blk: ByronBlock) -> bool:
    """``verifyBlockIntegrity cfg blk = verifyHeaderIntegrity cfg hdr && blockMatchesHeader hdr blk``
    with ``hdr = getHeader blk`` (BI:63-68); ``True`` for an EBB.
    """
    hdr = get_header(blk)
    return verify_header_integrity(cfg, hdr) and block_matches_header(hdr, blk)
