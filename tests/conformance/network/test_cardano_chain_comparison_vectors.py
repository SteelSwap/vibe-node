"""The node's Cardano chain comparison gives Haskell's Praos fetch decisions (M7.7.12c).

The node's block-fetch interface compares candidates with
:func:`vibe.cardano.node.kernel_fetch.cardano_chain_comparison`: the hard fork
``selectView`` and ``ChainOrder (HardForkTiebreakerView (CardanoEras c))``
under ``projectChainOrderConfig``. Within one Shelley-based era that is the
era's own ``PraosTiebreakerView`` order under the era's
``shelleyVRFTiebreakerFlavor`` (``hardForkChainSel``'s ``SameTiebreakerAcrossEras``
plays no part), so on same-era chains it must give what Haskell's Praos
comparison gives.

The evidence is Haskell's own: the fetch-decision vectors that
``test_fetch_decision_vectors.py`` replays (ouroboros-network 2.1.1.0's
``fetchDecisions`` and ouroboros-consensus's fragment comparison, computed by
the ``fetch-decision-traces`` exporter). Here each case's headers are wrapped
as ``HeaderWithTime`` of a ``HardForkHeader`` of one era (a pre-Conway era for
the cases with ``UnrestrictedVRFTiebreaker``, Conway for ``RestrictedVRFTiebreaker
5``; the exporter's other flavours belong to no Cardano era and are skipped),
the comparison is the node's, and every answer must equal Haskell's.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_fetch_decision_vectors as fdv  # noqa: E402

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra  # noqa: E402
from vibe.cardano.consensus.shelley import block as shelley_block  # noqa: E402
from vibe.cardano.network.blockfetch_decision import FetchDecisionPolicy  # noqa: E402
from vibe.cardano.node.kernel_fetch import cardano_chain_comparison  # noqa: E402

pytestmark = pytest.mark.conformance


class _Wrapped:
    """A vector header as the node's fetch decision sees it: ``HeaderWithTime`` of a
    ``HardForkHeader`` of era ``era``. The vector's fields stay readable (``hash``,
    ``size``) so the JSON renderers and the size policy work unchanged.
    """

    __slots__ = ("hdr", "hwt_header")

    def __init__(self, hdr: fdv.Hdr, era: int) -> None:
        self.hdr = hdr
        self.hwt_header = SimpleNamespace(era_index=era, header=hdr)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.hdr, name)

    def get_header_fields(self) -> Any:
        return self.hdr.get_header_fields()


def _era_of(case: dict[str, Any]) -> int | None:
    if case["flavor"] is None:
        return CardanoEra.SHELLEY + case["id"] % (CardanoEra.BABBAGE - CardanoEra.SHELLEY + 1)
    if case["flavor"] == 5:
        return CardanoEra.CONWAY
    return None


@pytest.fixture
def vector_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the Shelley-era ``tiebreakerView`` and ``blockNo`` read a vector header (``Hdr``)."""
    tiebreaker_view = shelley_block.tiebreaker_view
    header_block_no = shelley_block.header_block_no
    vector_select_view = fdv.select_view
    monkeypatch.setattr(
        shelley_block,
        "tiebreaker_view",
        lambda h: (
            vector_select_view(h).sv_tiebreaker_view
            if isinstance(h, fdv.Hdr)
            else tiebreaker_view(h)
        ),
    )
    monkeypatch.setattr(
        shelley_block,
        "header_block_no",
        lambda h: h.block_no if isinstance(h, fdv.Hdr) else header_block_no(h),
    )


def _cardano_case(raw: dict[str, Any], era: int) -> fdv.Case:
    """The vector case with wrapped headers and the node's Cardano comparison."""
    c = fdv.Case(raw)
    c.blocks = {h: _Wrapped(b, era) for h, b in c.blocks.items()}  # type: ignore[misc]
    c.current = c.frag(raw["current"])
    c.chains = [c.frag(p["chain"]) for p in raw["peers"]]
    c.praos = cardano_chain_comparison(None)
    c.cmp = fdv.ConstTrue(c.praos) if raw["comparison"] == "const-true" else c.praos
    pol = c.policy
    c.policy = FetchDecisionPolicy(
        max_in_flight_reqs_per_peer=pol.max_in_flight_reqs_per_peer,
        max_concurrency_bulk_sync=pol.max_concurrency_bulk_sync,
        max_concurrency_deadline=pol.max_concurrency_deadline,
        decision_loop_interval_genesis=pol.decision_loop_interval_genesis,
        decision_loop_interval_praos=pol.decision_loop_interval_praos,
        peer_salt=pol.peer_salt,
        bulk_sync_grace_period=pol.bulk_sync_grace_period,
        block_fetch_size=lambda h: h.size,
    )
    return c


def test_cardano_comparison_matches_haskell(
    vector_headers: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every answer of every same-era case (plausibility, the fragment order, the preference
    and the decisions it drives) is Haskell's, with the comparison the node runs.
    """
    vectors = [v for n in fdv.BATCH_NAMES for v in fdv._load(n)]
    ran = 0
    bad: dict[str, list[int]] = {}
    for v in vectors:
        era = _era_of(v["case"])
        if era is None:
            continue
        c = _cardano_case(v["case"], era)
        # run_case's ``chain_prefer`` reads the module's select view: the node's here.
        monkeypatch.setattr(fdv, "select_view", c.praos.select_view)
        got = fdv.run_case(c)
        for field in fdv.FIELDS:
            if got[field] != v["haskell"][field]:
                bad.setdefault(field, []).append(v["case"]["id"])
        ran += 1
    assert ran >= 500, ran
    assert not bad, {f: (len(ids), ids[:10]) for f, ids in bad.items()}


def test_wrapped_eras_cover_both_flavours() -> None:
    """The cases run cover the unrestricted flavour (Shelley to Babbage) and Conway's."""
    eras = {_era_of(v["case"]) for n in fdv.BATCH_NAMES for v in fdv._load(n)} - {None}
    assert eras == set(range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1))
