"""Interim: the Praos chain order of stored blocks, read with the legacy header decoder.

Haskell's ChainSel compares chains by ``selectView`` of their tip headers
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/SupportsProtocol.hs:53-62):
block number, then the ``PraosTiebreakerView`` that ``tiebreakerView`` reads
from the header
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Protocol.hs:32-41),
under the chain-order config of the era
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs:86-93).
The typed path is :func:`vibe.cardano.consensus.shelley.block.select_view` on a
``ShelleyHeader``. ChainDB does not hold typed headers yet, so this module
builds the same ``SelectView`` from the legacy decoder
(:func:`vibe.cardano.serialization.block.decode_block_header_raw` on the raw
header the VolatileDB returns), and ChainDB's tiebreaks
(``storage/chaindb.py``) use the real chain order now. It is deleted when
ChainSel moves to typed headers (M7.3.14 / M7.6.9). Its typed replacement is
:mod:`vibe.cardano.consensus.hardfork.cardano.chain_sel` (plan module 6.6b):
the hard fork chain order over ``HardForkHeader`` s, which the ported ChainSel
uses through ``cardano_chain_sel_config``; the live node switches to it at
the 6.9 cutover.

The tiebreak VRF is the one ``pTieBreakVRFValue`` names: the leader VRF output
(``bheaderL``) for TPraos headers, Shelley to Alonzo
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/TPraos.hs:133-139),
and the single ``hbVrfRes`` output from Babbage
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs:137-142).
The legacy decoder's ``vrf_output`` is the *nonce* VRF before Babbage, so the
leader VRF is read here from the header body (field 6).

Across eras the HFC uses ``SameTiebreakerAcrossEras`` between the
Shelley-based eras with the **later** era's chain-order config, and
``NoTiebreakerAcrossEras`` between Byron and Shelley
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs:176-184;
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Protocol/ChainSel.hs:36-47,152-166).
Byron's own tiebreaker (PBFT) is DEFER-LOW: Byron tips get no view, and a tie
with one is ``ShouldNotSwitch EQ``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.protocol.abstract import (
    SelectView,
    compare_select_view,
    prefer_candidate_select_view,
    should_switch,
)
from vibe.cardano.consensus.protocol.praos_common import (
    PRAOS_CHAIN_ORDER,
    PraosTiebreakerView,
    VRFTiebreakerFlavor,
    compare_tiebreaker_views,
)
from vibe.cardano.consensus.shelley.block import shelley_vrf_tiebreaker_flavor
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.serialization.block import (
    BlockHeader,
    decode_block_header,
    decode_block_header_raw,
)

__all__ = [
    "BlockChainOrderView",
    "LazyView",
    "chain_order_view_of_block",
    "chain_order_view_of_header",
    "chain_order_view_of_raw_header",
    "compare_block_views",
    "prefer_block_view",
]


@dataclass(frozen=True, slots=True)
class BlockChainOrderView:
    """A tip's ``SelectView`` together with its era (which picks the flavor)."""

    era: CardanoEra
    select_view: SelectView[PraosTiebreakerView]


def _tie_break_vrf(hdr: BlockHeader) -> bytes | None:
    if hdr.era >= CardanoEra.BABBAGE:
        return hdr.vrf_output
    # TPraos: the leader VRF certificate, header body field 6 ([output, proof]).
    try:
        header = legacy_cbor.loads(hdr.header_cbor)
        leader_vrf = header[0][6]
        out = leader_vrf[0]
    except ValueError, IndexError, TypeError, KeyError:
        return None
    return out if isinstance(out, bytes) else None


def chain_order_view_of_header(hdr: BlockHeader) -> BlockChainOrderView | None:
    """The chain-order view of a decoded Shelley-based header; ``None`` without a tiebreak VRF."""
    vrf = _tie_break_vrf(hdr)
    if vrf is None:
        return None
    tv = PraosTiebreakerView(
        ptv_slot_no=hdr.slot,
        ptv_issuer=VKey(hdr.issuer_vkey),
        ptv_issue_no=hdr.operational_cert.sequence_number,
        ptv_tie_break_vrf=vrf,
    )
    return BlockChainOrderView(
        era=hdr.era, select_view=SelectView(sv_block_no=hdr.block_number, sv_tiebreaker_view=tv)
    )


def chain_order_view_of_block(block_cbor: bytes | None) -> BlockChainOrderView | None:
    """The chain-order view of a stored block; ``None`` for Byron or a block that does not decode."""
    if block_cbor is None:
        return None
    try:
        hdr = decode_block_header(block_cbor)
    except Exception:  # Byron (ByronBlockNotSupported), Dijkstra, malformed bytes.
        return None
    return chain_order_view_of_header(hdr)


def chain_order_view_of_raw_header(
    header_cbor: bytes, era: CardanoEra
) -> BlockChainOrderView | None:
    """The chain-order view of a stored header (``[header_body, body_signature]``) of ``era``.

    What ChainDB reads from the VolatileDB (``GetRawHeader``, with the era from
    ``GetNestedCtxt``); ``None`` for Byron or a header that does not decode.
    """
    try:
        hdr = decode_block_header_raw(header_cbor, era)
    except ValueError, NotImplementedError:  # Byron (ByronBlockNotSupported), malformed bytes.
        return None
    return chain_order_view_of_header(hdr)


def _flavor(ours: CardanoEra, cand: CardanoEra) -> VRFTiebreakerFlavor:
    """The chain-order config of the later era (``SameTiebreakerAcrossEras``)."""
    return shelley_vrf_tiebreaker_flavor(max(ours, cand) < CardanoEra.CONWAY)


type LazyView = Callable[[], BlockChainOrderView | None]
"""A tip's view, read only when the block numbers tie (decoding a block is not free)."""


def prefer_block_view(
    ours_block_no: int,
    ours: LazyView,
    cand_block_no: int,
    cand: LazyView,
) -> bool:
    """``shouldSwitch (preferCandidate cfg ours cand)`` on two tips.

    A longer candidate always wins and a shorter one never does
    (``SelectView``'s ``ChainOrder``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/Abstract.hs:376-385).
    On equal block numbers the Praos chain order decides
    (:func:`~vibe.cardano.consensus.protocol.praos_common.compare_praos`); when
    either tip has no view (Byron) there is no tiebreaker and ours stays.
    """
    if ours_block_no != cand_block_no:
        return cand_block_no > ours_block_no
    ours_view, cand_view = ours(), cand()
    if ours_view is None or cand_view is None:
        return False
    return should_switch(
        prefer_candidate_select_view(
            PRAOS_CHAIN_ORDER,
            _flavor(ours_view.era, cand_view.era),
            ours_view.select_view,
            cand_view.select_view,
        )
    )


def compare_block_views(a_block_no: int, a: LazyView, b_block_no: int, b: LazyView) -> int:
    """The total ``Ord`` of two tips (``compare`` on ``SelectView``), for picking among candidates.

    Haskell sorts candidates with this order and never decides a switch with
    it (``ChainOrder``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/Abstract.hs:225-276;
    the HFC's ``AcrossEraCompare``). Without a view on either side the
    tiebreaker is ``EQ``.
    """
    if a_block_no != b_block_no:
        return (a_block_no > b_block_no) - (a_block_no < b_block_no)
    a_view, b_view = a(), b()
    if a_view is None or b_view is None:
        return 0
    return compare_select_view(compare_tiebreaker_views, a_view.select_view, b_view.select_view)
