"""Block integrity: contract for ``Ouroboros.Consensus.Shelley.Ledger.Integrity``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). The forge
checks the block it just made with :func:`verify_block_integrity` before
adopting it (``Ouroboros.Consensus.NodeKernel.forkBlockForging``), and the
ImmutableDB and VolatileDB use it to find corrupt blocks.

Haskell sources (cardano-node 11.2.4):

* ``I`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Integrity.hs;
* ``PP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs;
* ``TP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/TPraos.hs;
* ``BH`` = vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs
  (cardano-protocol 0.2.0.3, the second checkout ``vendor/pins.toml`` names).

Plan module 3.8 is split in three parts (Elder, 2026-12-24):
:func:`verify_header_integrity` is 3.8b (``m7.3.8b-envelope-checks``), which
needs only the typed header of plan module 1.5 and the KES of 1.2;
:func:`verify_block_integrity` is 3.8c (``m7.3.8c-block-integrity``), because
its ``blockMatchesHeader`` needs the body hash of plan module 1.12a. Storage
2.2/2.7 wait on 3.8c (rework plan §2.3 #9). 3.8c also gives
:func:`verify_header_integrity` the TPraos instance, ``ProtocolHeaderSupportsKES (TPraos
c)`` (TP:79-98), so the
integrity of a Shelley to Alonzo block is Haskell's too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vibe.cardano.consensus.shelley.block import ShelleyBlock

if TYPE_CHECKING:
    from vibe.cardano.protocol.praos.header import Header

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Integrity"

__all__ = ["verify_block_integrity", "verify_header_integrity"]


def verify_header_integrity(slots_per_kes_period: int, raw: Header) -> bool:
    """Verify the header's KES signature with the opcert's hot key.

    The evolution is ``t = slot // slots_per_kes_period - ocertKESPeriod``,
    or 0 when the opcert starts after the slot's KES period. The message is
    the header body's ``SignableRepresentation``: the body **re-serialised**
    at its own protocol major version (``serialize' (pvMajor (hbProtVer hb))
    hb``, BH:118-122; TPraos ``serialize' (pvMajor (bprotver bh)) bh``), not
    its original bytes. Unlike ``doValidateKESSignature`` (plan module 3.9)
    there is no KES-period window, opcert-signature or counter check here:
    only ``verifySignedKES``.

    ``raw`` is either protocol header: a Praos ``Header`` (Babbage, Conway)
    or a TPraos ``BHeader`` (Shelley to Alonzo; annotated ``Header`` only,
    because the TPraos header module is not a contract module). The two instances are the
    same computation over their own body type, so one function serves both,
    as the class method does in Haskell.

    Haskell: ``verifyHeaderIntegrity`` of ``instance ProtocolHeaderSupportsKES (Praos c)``
    (PP:79-96) and of ``instance ProtocolHeaderSupportsKES (TPraos c)`` (TP:79-98),
    re-exported by the ``module Ouroboros.Consensus.Shelley.Ledger.Integrity`` header
    (I:1-4); ``KES.verifySignedKES``
    (cardano-crypto-class ``Cardano/Crypto/KES/Class.hs:576-584``).

    Raises:
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``
            raises ``divide by zero``; no genesis allows it).
    """
    from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
    from vibe.cardano.protocol.praos import header as praos
    from vibe.cardano.protocol.tpraos import header as tpraos

    # The signable representation of the instance's own body type.
    signable = (
        tpraos.signable_representation
        if isinstance(raw, tpraos.BHeader)
        else praos.signable_representation
    )
    body = raw.body
    ocert = body.ocert
    current_kes_period = body.slot_no // slots_per_kes_period
    start_of_kes_period = ocert.kes_period
    t = (
        current_kes_period - start_of_kes_period
        if current_kes_period >= start_of_kes_period
        else 0
    )
    return kes_verify(ocert.vk_hot, CARDANO_KES_DEPTH, t, raw.sig, signable(body))  # type: ignore[arg-type]


def verify_block_integrity(slots_per_kes_period: int, block: ShelleyBlock) -> bool:
    """``verifyHeaderIntegrity`` of the block's header, then ``blockMatchesHeader``.

    Haskell's ``&&`` does not look at the body when the header's signature
    fails; Python's ``and`` does the same.

    Haskell: ``verifyBlockIntegrity`` (I:15-22).

    Raises:
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (from
            :func:`verify_header_integrity`).
    """
    from vibe.cardano.consensus.shelley.block import block_matches_header, get_header

    hdr = get_header(block)
    return verify_header_integrity(slots_per_kes_period, hdr.shelley_header_raw) and (
        block_matches_header(hdr, block)
    )
