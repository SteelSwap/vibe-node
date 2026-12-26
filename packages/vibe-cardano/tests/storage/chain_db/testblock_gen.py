"""Hypothesis generators and reference-model helpers over the storage ``TestBlock``.

The block itself, its codec and its chain-selection dictionaries moved to
:mod:`vibe.cardano.testing.chain_db_test_block` (m7.6.6a); these helpers
stay with the tests because they need Hypothesis.

The generators are those of ``Test/Ouroboros/Storage/ChainDB/Paths.hs``
(``genFirstBlock``, ``genSuccessor``, ``genChainHelper``, :69-149) as
Hypothesis strategies, plus ``successors``, ``chains`` and
``getFragmentBetween`` of the ChainDB reference model
(``Test/Ouroboros/Storage/ChainDB/Model.hs:970-994, 1044-1055, 1334-1355``),
which the Paths tests use as oracles.
"""

from __future__ import annotations

from collections.abc import Iterable

from hypothesis import strategies as st

from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    AnchorOrGenesis,
    anchor_to_hash,
)
from vibe.cardano.network.block import BlockHash, ChainHash, GenesisHash, HeaderHash
from vibe.cardano.testing.chain_db_test_block import (
    PrevInfo,
    TestBlock,
    TestBody,
    TestHeader,
    first_block,
    first_ebb,
    header_prev_info,
    mk_next_block_,
    mk_next_ebb_,
)

# ---------------------------------------------------------------------------
# Generators (Test/Ouroboros/Storage/ChainDB/Paths.hs:64-149)
# ---------------------------------------------------------------------------

#: ``currentChainBody`` (Paths.hs:64-67).
CURRENT_CHAIN_BODY = TestBody(0, True)
#: ``genBody`` of ``generateFork`` (Paths.hs:191-194): fork number 1 to 3.
FORK_BODY = st.builds(TestBody, st.integers(1, 3), st.just(True))


def gen_first_block(draw, gen_body) -> TestBlock:
    """``genFirstBlock`` (Paths.hs:69-76)."""
    body = draw(gen_body)
    return draw(st.sampled_from([first_block(0, body), first_ebb(body)]))


def gen_successor(draw, prev: PrevInfo, gen_body) -> TestBlock:
    """``genSuccessor`` (Paths.hs:78-106): an EBB (weight 1, never after an EBB) or a block (3)."""
    flds, prev_was_ebb, prev_length = prev
    prev_slot = flds.slot
    weights = ([] if prev_was_ebb else ["ebb"]) + ["block"] * 3
    if draw(st.sampled_from(weights)) == "ebb":
        slot = draw(st.integers(prev_slot + 1, prev_slot + 2))
        return mk_next_ebb_(flds, prev_length, slot, 0, draw(gen_body))
    slot = draw(st.integers(prev_slot + (0 if prev_was_ebb else 1), prev_slot + 2))
    return mk_next_block_(flds, prev_length, slot, draw(gen_body))


def gen_chain_helper(
    draw, gen_body, n: int, prev: PrevInfo | None
) -> AnchoredFragment[TestHeader]:
    """``genChainHelper`` (Paths.hs:108-149): ``n`` headers after ``prev`` (genesis if ``None``)."""
    if prev is None:
        if n == 0:
            return AnchoredFragment.empty(ANCHOR_GENESIS)
        first = gen_first_block(draw, gen_body)
        headers = [first.header]
        info = header_prev_info(first.header)
        n -= 1
        anchor: AnchorOrGenesis = ANCHOR_GENESIS
    else:
        flds = prev[0]
        anchor = Anchor(slot=flds.slot, hash=flds.hash, block_no=flds.block_no)
        headers, info = [], prev
    for _ in range(n):
        blk = gen_successor(draw, info, gen_body)
        headers.append(blk.header)
        info = header_prev_info(blk.header)
    return AnchoredFragment.from_oldest_first(anchor, headers)


@st.composite
def block_trees(draw, max_blocks: int = 40, disconnect: bool = True):
    """A VolatileDB's worth of headers: random forks, some with a missing predecessor.

    Each block extends a random earlier block (``genSuccessor``) or genesis
    (``genFirstBlock``). With ``disconnect``, a few blocks are then removed,
    so their successors' predecessors are not in the DB (garbage-collected or
    not yet arrived). Returns ``(headers, removed)``.
    """
    n = draw(st.integers(0, max_blocks))
    headers: list[TestHeader] = []
    fork_no = 0
    for _ in range(n):
        fork_no += 1  # unique bodies, so equal slots still give distinct blocks
        body = st.just(TestBody(fork_no, True))
        if not headers or draw(st.integers(0, 9)) == 0:
            headers.append(gen_first_block(draw, body).header)
        else:
            parent = draw(st.sampled_from(headers))
            headers.append(gen_successor(draw, header_prev_info(parent), body).header)
    removed: list[TestHeader] = []
    if disconnect and headers:
        k = draw(st.integers(0, min(3, len(headers))))
        idx = draw(st.lists(st.integers(0, len(headers) - 1), min_size=k, max_size=k, unique=True))
        removed = [headers[i] for i in idx]
        headers = [h for i, h in enumerate(headers) if i not in set(idx)]
    return headers, removed


# ---------------------------------------------------------------------------
# The ChainDB reference model (Test/Ouroboros/Storage/ChainDB/Model.hs)
# ---------------------------------------------------------------------------


def model_successors(hdrs: Iterable[TestHeader]) -> dict[ChainHash, dict[HeaderHash, TestHeader]]:
    """``successors`` (Model.hs:1044-1055): predecessor hash to its successors by hash."""
    out: dict[ChainHash, dict[HeaderHash, TestHeader]] = {}
    for h in hdrs:
        out.setdefault(h.prev_hash, {})[h.hash] = h
    return out


def model_chains_from(hdrs: Iterable[TestHeader], root: ChainHash) -> list[list[TestHeader]]:
    """``chains`` (Model.hs:970-994), started at ``root`` instead of ``Chain.Genesis``.

    ``go ch``: if the head of ``ch`` has successors, the chains through each of
    them (successors in ``Map.elems`` order, ascending hash), else ``[ch]``
    ("Always Extend"). From genesis this is exactly ``chains``.
    """
    fwd = model_successors(hdrs)

    def go(head: ChainHash, ch: list[TestHeader]) -> list[list[TestHeader]]:
        succs = [fwd[head][k] for k in sorted(fwd.get(head, {}))]
        if not succs:
            return [ch]
        out: list[list[TestHeader]] = []
        for b in succs:
            out.extend(go(BlockHash(b.hash), [*ch, b]))
        return out

    return go(root, [])


def model_get_fragment_between(
    bs: dict[HeaderHash, TestHeader], anchor: AnchorOrGenesis, h: ChainHash
) -> AnchoredFragment[TestHeader] | None:
    """``getFragmentBetween`` (Model.hs:1334-1355): the fragment from ``anchor`` to ``h``.

    Matches the anchor by hash only, as the model does.
    """
    blocks: list[TestHeader] = []
    while True:
        if h == anchor_to_hash(anchor):
            return AnchoredFragment.from_newest_first(anchor, blocks)
        if isinstance(h, GenesisHash):
            return None
        block = bs.get(h.hash)
        if block is None:
            return None
        blocks.append(block)
        h = block.prev_hash
