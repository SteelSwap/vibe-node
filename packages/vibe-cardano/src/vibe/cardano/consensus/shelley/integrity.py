"""Block integrity: contract for ``Ouroboros.Consensus.Shelley.Ledger.Integrity``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). The forge
checks the block it just made with :func:`verify_block_integrity` before
adopting it (``Ouroboros.Consensus.NodeKernel.forkBlockForging``).

Haskell sources (cardano-node 11.2.4):

* ``I`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Integrity.hs;
* ``PP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs.

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``Header`` (the Praos protocol header, m7.1.0
``protocol.praos.header``).

Filled in by plan module 3.8 (``m7.3.8-header-envelope``): rework plan §2.3
#9 gives 3.8 ``verify_block_integrity`` and ``verify_header_integrity``, which
storage 2.2/2.7 wait on.
"""

# ruff: noqa: F821

from __future__ import annotations

from vibe.cardano.consensus.shelley.block import ShelleyBlock

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Integrity"

_OWNER = "m7.3.8-header-envelope"

__all__ = ["verify_block_integrity", "verify_header_integrity"]


def verify_header_integrity(slots_per_kes_period: int, raw: Header) -> bool:
    """Verify the KES signature of the header body with the opcert's hot key at
    evolution ``slot // slots_per_kes_period - ocert_kes_period`` (0 if negative).

    Haskell: ``verifyHeaderIntegrity`` of ``instance ProtocolHeaderSupportsKES (Praos c)``
    (PP:77-96), re-exported by I:3-5.
    """
    raise NotImplementedError(_OWNER)


def verify_block_integrity(slots_per_kes_period: int, block: ShelleyBlock) -> bool:
    """``verifyHeaderIntegrity`` of the block's header and ``blockMatchesHeader``.

    Haskell: ``verifyBlockIntegrity`` (I:15-22).
    """
    raise NotImplementedError(_OWNER)
