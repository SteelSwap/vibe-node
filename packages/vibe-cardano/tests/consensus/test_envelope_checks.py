"""The Praos envelope checks and ``verifyHeaderIntegrity`` (m7.3.8b).

Haskell: ``Ouroboros.Consensus.Shelley.Protocol.EnvelopeChecks`` (``envelopeCheck``,
``EnvelopeError``), ``Ouroboros.Consensus.Shelley.Protocol.Praos`` (``envelopeChecks``,
``verifyHeaderIntegrity``), ``Ouroboros.Consensus.Shelley.Ledger.Ledger``
(``additionalEnvelopeChecks``) and the hard fork block's per-era hook
(``HardFork/Combinator/Ledger.hs:392-440`` with ``distribTopLevelConfig``,
``Basics.hs:270-307``).

Evidence, strongest first:

* **Haskell verdicts already given**: the 460 Conway headers of three
  ImmutableDB chunks an 11.2.4 node wrote and adopted
  (``tests/fixtures/haskell-db/preview/immutable``). Haskell's ChainSel ran
  their KES check, so ``verify_header_integrity`` is true on every one; and
  each passes the whole ``validateEnvelope`` with the Praos block-specific
  checks plugged in. Their sizes fit preview's published genesis limits
  (max header 863 of 1100 bytes, max body 57,077 of 65,536), which stand in
  for the ledger's limits here: the ledger's own values at those slots are not
  in a fixture, so this is a consistency check of the adopted chain, not a
  limit verdict. The gen-header frozen vectors' verdicts are in
  ``tests/conformance/consensus/test_header_integrity_vectors.py``.
* **Supporting only** (plan rule 6): crafted limits and protocol versions on
  those real headers give the ``EnvelopeError`` constructor and fields
  ``envelopeCheck``'s code gives. The Haskell-computed verdicts for the same
  requests are the ``envelope_checks`` and ``verify_header_integrity`` oracle
  ops (``tests/conformance/consensus/test_envelope_oracle.py``), which skip
  until their image is built.
"""

from __future__ import annotations

from dataclasses import fields, replace
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version
from vibe.cardano.consensus import header_validation as hv
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.basics import (
    complete_consensus_config,
    complete_ledger_config,
    distrib_top_level_config,
)
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkEnvelopeErrFromEra
from vibe.cardano.consensus.hardfork.combinator.protocol import (
    HardForkConsensusConfig,
    HardForkLedgerView,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    TRANSITION_IMPOSSIBLE,
    Current,
    HardForkLedgerConfig,
    HardForkState,
    Past,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.hardfork.history.era_params import default_era_params
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND, Shape
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.consensus.protocol.praos import (
    PraosConfig,
    PraosLedgerView,
    PraosParams,
    mk_praos_params,
)
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley.block import (
    BlockSizeTooLarge,
    EnvelopeError,
    EnvelopeHeaderView,
    HeaderSizeTooLarge,
    ObsoleteNode,
    ShelleyHeader,
    envelope_check,
    envelope_checks,
    mk_shelley_header,
)
from vibe.cardano.consensus.shelley.integrity import verify_header_integrity
from vibe.cardano.ledger.core.base_types import (
    PositiveUnitInterval,
    ProtVer,
    mk_active_slot_coeff,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.eras.shelley.api.validation import ChainChecksPParams
from vibe.cardano.protocol.praos.header import Header, decode_header, header_size, mk_header

TESTS = Path(__file__).resolve().parents[1]
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"

#: Preview's published Shelley genesis (infra/preview-deploy/haskell-preview/config/shelley-genesis.json).
PREVIEW_SLOTS_PER_KES_PERIOD = 129600
PREVIEW_MAX_BH_SIZE = 1100
PREVIEW_MAX_BB_SIZE = 65536
PREVIEW_ASC = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))

#: cardano-node 11.2.4 without ``ExperimentalHardForksEnabled``: ``MaxMajorProtVer 11``.
MAX_PV = MaxMajorProtVer(Version(11))


def _praos_params(max_pv: MaxMajorProtVer = MAX_PV) -> PraosParams:
    return mk_praos_params(
        CardanoEra.CONWAY,
        slots_per_kes_period=PREVIEW_SLOTS_PER_KES_PERIOD,
        active_slots_coeff=PREVIEW_ASC,
        security_param=432,
        max_kes_evolutions=62,
        max_major_pv=max_pv,
    )


EI = fixed_epoch_info(86400, SlotLength(Fraction(1)))
CFG = PraosConfig(_praos_params(), EI)


def _lv(
    pv: tuple[int, int] = (11, 0),
    max_header: int = PREVIEW_MAX_BH_SIZE,
    max_body: int = PREVIEW_MAX_BB_SIZE,
) -> PraosLedgerView:
    return PraosLedgerView(
        plv_pool_distr=PoolDistr({}, unsafe_non_zero(Coin(1))),
        plv_max_header_size=max_header,
        plv_max_body_size=max_body,
        plv_protocol_version=ProtVer(*pv),
    )


def _chain() -> list[Header]:
    out = []
    for chunk in (30380, 30381, 30382):
        data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        for i in range(0, len(sec), 56):  # Secondary.Entry (Secondary.hs:60-104)
            e = sec[i : i + 56]
            start = int.from_bytes(e[0:8]) + int.from_bytes(e[8:10])
            raw = data[start : start + int.from_bytes(e[10:12])]
            out.append(decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, raw))
    return out


@pytest.fixture(scope="module")
def chain() -> list[Header]:
    return _chain()


def _flip_kes_sig(h: Header) -> Header:
    sig = bytearray(h.sig)
    sig[0] ^= 0x01
    return mk_header(h.body, bytes(sig))


# ---------------------------------------------------------------------------
# verifyHeaderIntegrity
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_header_integrity_holds_on_the_haskell_chain(chain: list[Header]) -> None:
    """Haskell adopted all 460 headers, so their KES signatures verify."""
    assert len(chain) == 460
    bad = [
        i
        for i, h in enumerate(chain)
        if not verify_header_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, h)
    ]
    assert not bad


def test_header_integrity_fails_with_a_flipped_signature_byte(chain: list[Header]) -> None:
    """Supporting: the oracle's ``verify_header_integrity`` gives Haskell's verdict."""
    assert not verify_header_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, _flip_kes_sig(chain[0]))


def _non_minimal_block_no(h: Header) -> Header:
    """``h`` with ``hbBlockNo`` re-written as a non-minimal 8-byte uint (0x1b).

    The decoded body is unchanged, but its original bytes are 4 bytes longer
    than its re-encoding, so the original-bytes and the re-encoded messages differ.
    """
    raw = h.memo.original_bytes
    assert raw[:3] == b"\x82\x8a\x1a"  # [body(10 fields), sig], hbBlockNo a uint32
    nc = raw[:2] + b"\x1b" + bytes(4) + raw[3:]
    return decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, nc)


def test_header_integrity_signs_the_reencoded_body(chain: list[Header]) -> None:
    """The message is ``getSignableRepresentation`` (BH:118-122), the body
    re-serialised, not its original bytes: with a non-minimal ``hbBlockNo``
    the original body bytes differ from the re-encoding, and the signature
    (made over the canonical body) still verifies. Signing the original bytes
    would fail here. Supporting until the ``verify_header_integrity`` oracle op
    answers the same header (``test_envelope_oracle.py``).
    """
    h = chain[0]
    nc = _non_minimal_block_no(h)
    assert nc.body == h.body
    assert header_size(nc) == header_size(h) + 4
    assert verify_header_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, nc)


def test_header_integrity_rejects_a_zero_kes_period_length(chain: list[Header]) -> None:
    with pytest.raises(ZeroDivisionError):
        verify_header_integrity(0, chain[0])


# ---------------------------------------------------------------------------
# envelopeCheck / envelopeChecks
# ---------------------------------------------------------------------------


def _ccd(max_header: int, max_body: int) -> ChainChecksPParams:
    return ChainChecksPParams(max_header, max_body, ProtVer(11, 0))


def test_envelope_check_order_and_fields() -> None:
    """``envelopeCheck``: protocol version, then header size, then body size (EC:77-91)."""
    ccd = _ccd(10, 20)
    envelope_check(11, ccd, EnvelopeHeaderView(11, 10, 20))
    with pytest.raises(ObsoleteNode) as e:
        envelope_check(11, ccd, EnvelopeHeaderView(12, 11, 21))
    assert e.value == ObsoleteNode(12, 11)
    with pytest.raises(HeaderSizeTooLarge) as e2:
        envelope_check(11, ccd, EnvelopeHeaderView(11, 11, 21))
    assert e2.value == HeaderSizeTooLarge(11, 10)
    with pytest.raises(BlockSizeTooLarge) as e3:
        envelope_check(11, ccd, EnvelopeHeaderView(11, 10, 21))
    assert e3.value == BlockSizeTooLarge(21, 20)
    assert all(
        issubclass(c, EnvelopeError) for c in (ObsoleteNode, HeaderSizeTooLarge, BlockSizeTooLarge)
    )


@pytest.mark.golden
def test_the_haskell_chain_passes_envelope_checks(chain: list[Header]) -> None:
    for h in chain:
        envelope_checks(CFG, _lv(), h)


def test_header_size_is_the_original_byte_length(chain: list[Header]) -> None:
    h = chain[0]
    size = header_size(h)
    assert size == len(h.memo.original_bytes)
    envelope_checks(CFG, _lv(max_header=size), h)
    with pytest.raises(HeaderSizeTooLarge) as e:
        envelope_checks(CFG, _lv(max_header=size - 1), h)
    assert e.value == HeaderSizeTooLarge(size, size - 1)


def test_body_size_is_the_header_claim(chain: list[Header]) -> None:
    h = chain[0]
    claimed = h.body.body_size
    envelope_checks(CFG, _lv(max_body=claimed), h)
    with pytest.raises(BlockSizeTooLarge) as e:
        envelope_checks(CFG, _lv(max_body=claimed - 1), h)
    assert e.value == BlockSizeTooLarge(claimed, claimed - 1)


def test_obsolete_node_reads_the_ledger_protocol_version(chain: list[Header]) -> None:
    """``ehvProtVer`` is ``plvProtocolVersion``'s major, not ``hbProtVer`` (PP:58-75)."""
    h = chain[0]
    assert h.body.prot_ver.major == 11
    with pytest.raises(ObsoleteNode) as e:
        envelope_checks(CFG, _lv(pv=(12, 0)), h)
    assert e.value == ObsoleteNode(12, 11)
    # A PV 12 header on a PV 11 ledger is accepted.
    pv12 = mk_header(replace(h.body, prot_ver=ProtVer(12, 0)), h.sig)
    envelope_checks(CFG, _lv(pv=(11, 0)), pv12)
    # With ExperimentalHardForksEnabled the node's max is 12.
    envelope_checks(
        PraosConfig(_praos_params(MaxMajorProtVer(Version(12))), EI), _lv(pv=(12, 0)), h
    )


def test_protocol_version_is_checked_before_the_sizes(chain: list[Header]) -> None:
    with pytest.raises(ObsoleteNode):
        envelope_checks(CFG, _lv(pv=(12, 0), max_header=0, max_body=0), chain[0])
    with pytest.raises(HeaderSizeTooLarge):
        envelope_checks(CFG, _lv(max_header=0, max_body=0), chain[0])


# ---------------------------------------------------------------------------
# ValidateEnvelope (ShelleyBlock): additionalEnvelopeChecks inside validateEnvelope
# ---------------------------------------------------------------------------

SHELLEY_TLC = TopLevelConfig(CFG, None, None, None, None, {})


@pytest.mark.golden
def test_validate_envelope_accepts_the_haskell_chain(chain: list[Header]) -> None:
    """The generic checks and the Praos ``envelopeChecks`` together, as Haskell ran them."""
    hdrs = [mk_shelley_header(h) for h in chain]
    for prev, hdr in zip(hdrs, hdrs[1:], strict=False):
        hv.validate_envelope(SHELLEY_TLC, _lv(), hv.get_ann_tip(prev), hdr)


def test_validate_envelope_wraps_the_envelope_error(chain: list[Header]) -> None:
    """``OtherHeaderEnvelopeError`` holds the ``EnvelopeError`` (HV:280-281, LL:746-752)."""
    prev, hdr = mk_shelley_header(chain[0]), mk_shelley_header(chain[1])
    assert ShelleyHeader.other_header_envelope_error() is EnvelopeError
    with pytest.raises(hv.OtherHeaderEnvelopeError) as e:
        hv.validate_envelope(SHELLEY_TLC, _lv(pv=(12, 0)), hv.get_ann_tip(prev), hdr)
    assert e.value.error == ObsoleteNode(12, 11)


# ---------------------------------------------------------------------------
# The hard fork block: distribTopLevelConfig and the per-era hook
# ---------------------------------------------------------------------------

_N_ERAS = 7  # Byron .. Conway
_SHAPE = Shape(tuple(default_era_params(432, SlotLength(Fraction(1))) for _ in range(_N_ERAS)))


def _hfc_tlc() -> TopLevelConfig:
    consensus = tuple(_praos_params() if i == CardanoEra.CONWAY else None for i in range(_N_ERAS))
    return TopLevelConfig(
        protocol=HardForkConsensusConfig(k=432, shape=_SHAPE, per_era=consensus),
        ledger=HardForkLedgerConfig(shape=_SHAPE, per_era=(None,) * _N_ERAS),
        block=None,
        codec=None,
        storage=None,
        checkpoints={},
    )


def _hfc_view(lv: PraosLedgerView) -> HardForkLedgerView:
    past = tuple(Past(INIT_BOUND, INIT_BOUND) for _ in range(CardanoEra.CONWAY))
    return HardForkLedgerView(TRANSITION_IMPOSSIBLE, HardForkState(past, Current(INIT_BOUND, lv)))


def test_distrib_top_level_config_completes_each_era() -> None:
    cfgs = distrib_top_level_config(EI, _hfc_tlc())
    assert len(cfgs) == _N_ERAS
    conway = cfgs[CardanoEra.CONWAY]
    assert conway.protocol == PraosConfig(_praos_params(), EI)
    assert conway.checkpoints == {}
    assert cfgs[0].protocol is None and cfgs[0].ledger is None
    assert complete_consensus_config(_praos_params(), EI) == PraosConfig(_praos_params(), EI)
    # The class defaults: completeConsensusConfig _ _ = id, completeLedgerConfig _ _ = id.
    marker = object()
    assert complete_consensus_config(marker, EI) is marker
    assert complete_ledger_config(marker, EI) is marker


PREVIEW_CONFIG = TESTS.parents[2] / "infra/preview-deploy/haskell-preview/config/config.json"


def test_complete_ledger_config_on_the_cardano_ledger_config() -> None:
    """``completeLedgerConfig`` per era (Ledger.hs:238-251, ByronHFC.hs:269-278):
    each Shelley-based era's cached config with ``SL.epochInfo`` replaced, Byron's
    ``byronLedgerConfig``, from preview's published node config.
    """
    from vibe.cardano.consensus.byron.ledger import ByronPartialLedgerConfig
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.shelley.ledger import ShelleyPartialLedgerConfig
    from vibe.cardano.node.cardano_config import build_node_configuration

    if not PREVIEW_CONFIG.exists():
        pytest.skip("preview config not present")
    npc = build_node_configuration(["run", "--config", str(PREVIEW_CONFIG)]).protocol_config
    per_era = cardano_ledger_config(read_cardano_protocol_params(npc)).per_era
    assert isinstance(per_era[0], ByronPartialLedgerConfig)
    assert complete_ledger_config(per_era[0], EI) is per_era[0].byron_ledger_config
    for p in per_era[1:]:
        assert isinstance(p, ShelleyPartialLedgerConfig)
        done = complete_ledger_config(p, EI)
        cached = p.shelley_ledger_config
        g, g0 = done.shelley_ledger_globals, cached.shelley_ledger_globals
        assert g.epoch_info is EI and g0.epoch_info is not EI  # the partial is untouched
        others = [f.name for f in fields(g) if f.name != "epoch_info"]
        assert [getattr(g, n) for n in others] == [getattr(g0, n) for n in others]
        assert [
            getattr(done, f.name) for f in fields(done) if f.name != "shelley_ledger_globals"
        ] == [
            getattr(cached, f.name) for f in fields(cached) if f.name != "shelley_ledger_globals"
        ]


def test_distrib_top_level_config_drops_the_checkpoints() -> None:
    """Only the hard fork block's own ``validateEnvelope`` reads checkpoints (Basics.hs:282-287)."""
    tlc = replace(_hfc_tlc(), checkpoints={1: b"\x00" * 32})
    assert all(c.checkpoints == {} for c in distrib_top_level_config(EI, tlc))


def _hfc_pair(chain: list[Header]) -> tuple[HardForkHeader, HardForkHeader]:
    return (
        HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(chain[0])),
        HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(chain[1])),
    )


def test_hfc_matching_era_runs_the_praos_envelope_checks(chain: list[Header]) -> None:
    prev, hdr = _hfc_pair(chain)
    tlc = _hfc_tlc()
    hv.validate_envelope(tlc, _hfc_view(_lv()), hv.get_ann_tip(prev), hdr)
    size = header_size(chain[1])
    with pytest.raises(hv.OtherHeaderEnvelopeError) as e:
        hv.validate_envelope(tlc, _hfc_view(_lv(max_header=size - 1)), hv.get_ann_tip(prev), hdr)
    err = e.value.error
    assert isinstance(err, HardForkEnvelopeErrFromEra)
    assert err.era == CardanoEra.CONWAY
    assert err.error == HeaderSizeTooLarge(size, size - 1)


def test_hfc_era_config_reads_the_node_max_pv(chain: list[Header]) -> None:
    """The Conway ``PraosParams``' ``praosMaxMajorPV`` reaches ``envelopeChecks``."""
    prev, hdr = _hfc_pair(chain)
    with pytest.raises(hv.OtherHeaderEnvelopeError) as e:
        hv.validate_envelope(_hfc_tlc(), _hfc_view(_lv(pv=(12, 0))), hv.get_ann_tip(prev), hdr)
    assert e.value.error.error == ObsoleteNode(12, 11)
