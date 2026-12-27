"""Diffusion pipelining of Shelley-based blocks: one trap header per block number and hot identity.

Haskell: ``Ouroboros.Consensus.Shelley.Node.DiffusionPipelining``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/DiffusionPipelining.hs,
``SDP`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc): ``HotIdentity``
(SDP:30-40), ``ShelleyTentativeHeaderState`` (SDP:42-59),
``ShelleyTentativeHeaderView`` (SDP:61-65) and the
``BlockSupportsDiffusionPipelining (ShelleyBlock proto era)`` instance
(SDP:70-111). Plan module 6.6b (``m7.6.6b-chainsel-cardano``).

A header may be pipelined iff no trap header (a pipelined header whose body
turned out invalid) with the same block number and the same hot identity
was pipelined before. The hot identity is the cold key hash *and* the opcert
issue number, so the owner of a compromised opcert can issue a new one and
get pipelined again (SDP:33-37). ChainSel keeps one state for the headers it
pipelined; block fetch keeps one per peer for the headers they sent (SDP:47-56).

Python representation: the class dictionary of
``BlockSupportsDiffusionPipelining`` is :data:`SHELLEY_DIFFUSION_PIPELINING`
(see :mod:`vibe.cardano.consensus.block.supports_diffusion_pipelining`);
``WithOrigin BlockNo`` is ``ORIGIN`` or an ``int``. It reads the header
through :func:`~vibe.cardano.consensus.shelley.block.p_header_issuer` and
:func:`~vibe.cardano.consensus.shelley.block.p_header_issue_no`, so both the
Praos and the TPraos headers work.
"""

# Haskell counterpart: Ouroboros.Consensus.Shelley.Node.DiffusionPipelining. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.shelley.block import (
    ShelleyHeader,
    header_block_no,
    p_header_issue_no,
    p_header_issuer,
)
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.keys import hash_key
from vibe.cardano.network.block import ORIGIN, Origin

__all__ = [
    "SHELLEY_DIFFUSION_PIPELINING",
    "HotIdentity",
    "ShelleyDiffusionPipelining",
    "ShelleyTentativeHeaderState",
    "ShelleyTentativeHeaderView",
]


@dataclass(frozen=True, slots=True, order=True)
class HotIdentity:
    """The issuer of a header for pipelining: cold key hash and opcert issue number.

    Haskell: ``data HotIdentity c = HotIdentity {hiIssuer, hiIssueNo}``,
    deriving ``Eq, Ord`` (SDP:30-40).

    Attributes:
        hi_issuer: ``hiIssuer``: Blake2b-224 of the cold verification key (``SL.hashKey``).
        hi_issue_no: ``hiIssueNo``: the opcert counter (``Word64``).
    """

    hi_issuer: KeyHash
    hi_issue_no: int


@dataclass(frozen=True, slots=True)
class ShelleyTentativeHeaderState:
    """The block number of the last trap header and the identities that issued traps at it.

    Haskell: ``data ShelleyTentativeHeaderState proto = ShelleyTentativeHeaderState
    !(WithOrigin BlockNo) !(Set (HotIdentity (ProtoCrypto proto)))`` (SDP:42-59).

    Attributes:
        last_block_no: the trap headers' block number, ``ORIGIN`` before the first.
        bad_identities: the hot identities of the trap headers at ``last_block_no``.
    """

    last_block_no: int | Origin
    bad_identities: frozenset[HotIdentity]


@dataclass(frozen=True, slots=True)
class ShelleyTentativeHeaderView:
    """Haskell: ``data ShelleyTentativeHeaderView proto = ShelleyTentativeHeaderView BlockNo
    (HotIdentity (ProtoCrypto proto))`` (SDP:61-65).
    """

    block_no: int
    identity: HotIdentity


def _compare_with_origin(bno: int, last: int | Origin) -> int:
    """``compare (NotOrigin bno) last``: ``Origin`` is below every block number."""
    if isinstance(last, Origin):
        return 1
    return (bno > last) - (bno < last)


class ShelleyDiffusionPipelining:
    """``BlockSupportsDiffusionPipelining (ShelleyBlock proto era)`` (SDP:70-111)."""

    __slots__ = ()

    def initial_tentative_header_state(self) -> ShelleyTentativeHeaderState:
        """Haskell: ``initialTentativeHeaderState _ = ShelleyTentativeHeaderState Origin Set.empty`` (SDP:84-85)."""
        return ShelleyTentativeHeaderState(ORIGIN, frozenset())

    def tentative_header_view(self, bcfg: Any, hdr: ShelleyHeader) -> ShelleyTentativeHeaderView:
        """``ShelleyTentativeHeaderView (blockNo hdr) (HotIdentity (hashKey (pHeaderIssuer sph))
        (pHeaderIssueNo sph))``; the block config is unused.

        Haskell: ``tentativeHeaderView`` (SDP:87-93).
        """
        raw = hdr.shelley_header_raw
        return ShelleyTentativeHeaderView(
            header_block_no(hdr),
            HotIdentity(hash_key(p_header_issuer(raw)), p_header_issue_no(raw)),
        )

    def apply_tentative_header_view(
        self, view: ShelleyTentativeHeaderView, st: ShelleyTentativeHeaderState
    ) -> ShelleyTentativeHeaderState | None:
        """``case compare (NotOrigin bno) lastBlockNo``: ``LT`` refuses; ``EQ`` accepts a new
        identity and records it; ``GT`` resets to this block number and identity.

        Haskell: ``applyTentativeHeaderView`` (SDP:95-111).
        """
        c = _compare_with_origin(view.block_no, st.last_block_no)
        if c < 0:
            return None
        if c == 0:
            if view.identity in st.bad_identities:
                return None
            return ShelleyTentativeHeaderState(
                st.last_block_no, st.bad_identities | {view.identity}
            )
        return ShelleyTentativeHeaderState(view.block_no, frozenset({view.identity}))


SHELLEY_DIFFUSION_PIPELINING = ShelleyDiffusionPipelining()
"""The single :class:`ShelleyDiffusionPipelining` (every Shelley-based era shares it)."""
