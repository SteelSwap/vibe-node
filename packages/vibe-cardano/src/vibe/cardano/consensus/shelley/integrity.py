"""Block integrity: contract for ``Ouroboros.Consensus.Shelley.Ledger.Integrity``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). The forge
checks the block it just made with :func:`verify_block_integrity` before
adopting it (``Ouroboros.Consensus.NodeKernel.forkBlockForging``), and the
ImmutableDB and VolatileDB use it to find corrupt blocks.

Haskell sources (cardano-node 11.2.4):

* ``I`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Integrity.hs;
* ``PP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs;
* ``BH`` = vendor/cardano-ledger/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs.

Plan module 3.8 is split in three parts (Elder, 2026-12-24):
:func:`verify_header_integrity` is 3.8b (``m7.3.8b-envelope-checks``), which
needs only the typed header of plan module 1.5 and the KES of 1.2;
:func:`verify_block_integrity` is 3.8c (``m7.3.8c-block-integrity``), because
its ``blockMatchesHeader`` needs the body hash of plan module 1.12. Storage
2.2/2.7 wait on 3.8c (rework plan §2.3 #9).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vibe.cardano.consensus.shelley.block import ShelleyBlock

if TYPE_CHECKING:
    from vibe.cardano.protocol.praos.header import Header

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Integrity"

_BLOCK = "m7.3.8c-block-integrity"

__all__ = ["verify_block_integrity", "verify_header_integrity"]


def verify_header_integrity(slots_per_kes_period: int, raw: Header) -> bool:
    """Verify the header's KES signature with the opcert's hot key.

    The evolution is ``t = slot // slots_per_kes_period - ocertKESPeriod``,
    or 0 when the opcert starts after the slot's KES period. The message is
    the header body's ``SignableRepresentation``: the body **re-serialised**
    at its own protocol major version (``serialize' (pvMajor (hbProtVer hb))
    hb``, BH:118-122), not its original bytes. Unlike
    ``doValidateKESSignature`` (plan module 3.9) there is no KES-period
    window, opcert-signature or counter check here: only ``verifySignedKES``.

    Haskell: ``verifyHeaderIntegrity`` of ``instance ProtocolHeaderSupportsKES (Praos c)``
    (PP:80-96), re-exported by I:3-5; ``KES.verifySignedKES``
    (cardano-crypto-class ``Cardano/Crypto/KES/Class.hs:576-584``).

    Raises:
        ZeroDivisionError: ``slots_per_kes_period`` is 0 (Haskell's ``div``
            raises ``divide by zero``; no genesis allows it).
    """
    from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
    from vibe.cardano.protocol.praos.header import signable_representation

    body = raw.body
    ocert = body.ocert
    current_kes_period = body.slot_no // slots_per_kes_period
    start_of_kes_period = ocert.kes_period
    t = (
        current_kes_period - start_of_kes_period
        if current_kes_period >= start_of_kes_period
        else 0
    )
    return kes_verify(ocert.vk_hot, CARDANO_KES_DEPTH, t, raw.sig, signable_representation(body))


def verify_block_integrity(slots_per_kes_period: int, block: ShelleyBlock) -> bool:
    """``verifyHeaderIntegrity`` of the block's header and ``blockMatchesHeader``.

    Plan module 3.8c (after plan module 1.12's body hash).

    Haskell: ``verifyBlockIntegrity`` (I:15-22).
    """
    raise NotImplementedError(_BLOCK)
