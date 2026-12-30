"""Things common to the Praos protocols: contract for ``Ouroboros.Consensus.Protocol.Praos.Common``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It holds the
Praos chain order (``comparePraos`` with the per-era ``VRFTiebreakerFlavor``),
``MaxMajorProtVer``, the forging credentials ``PraosCanBeLeader`` and the
``PraosNonces`` view used by the node's queries.

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), ``C`` =
vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Common.hs.

**The restricted chain order is not transitive** (the Haddock note on the ``ChainOrder
(PraosTiebreakerView c)`` instance, C:187-270). Whether to
switch is decided by :func:`prefer_candidate`, pairwise, exactly where Haskell
calls ``preferCandidate``. The total ``Ord`` (:func:`compare_tiebreaker_views`,
always unrestricted) is only for sorting candidates, as Haskell's ChainSel and
BlockFetch do; it never decides a switch.

Not mirrored, with the reason: ``PraosCredentialsAgent`` (C:296-297) and the
``KESAgentContext`` path of ``instantiatePraosCredentials`` (C:327-330): the
KES agent is NEW (plan §7.2, kes-agent).

Python representation: ``OutputVRF`` is ``bytes`` (the VRF output, compared
length first and then byte by byte, as ``Ord (OutputVRF v)`` does through
``ByteArray``; for the fixed 64-byte outputs that is big-endian
numeric order); ``Ordering`` is ``-1``/``0``/``1``.

Type-only imports: ``Version`` (m7.1.0 ``binary.decoding``, Haskell's
``Cardano.Ledger.Binary.Version``, the major protocol version) and ``Nonce``
(m7.4.0a ``ledger.core.base_types``); ``VKey``, ``KeyHash`` (m7.1.0
``ledger.core.keys``); ``OCert`` (m7.1.0 ``protocol.praos.header``);
``KesSecretKey`` (m7.1.0 ``crypto.kes``). The VRF signing key is ``bytes``, as
in m7.1.0 ``crypto.vrf``.

The chain order is implemented by plan module 3.5
(``m7.3.5-praos-chain-order``) and checked against Haskell's own answers in
tests/conformance/vectors/consensus/chain-order/ (infra/ledger-oracle
README, "Consensus traces"). Plan module 3.10 (``m7.3.10-hotkey``) filled
``instantiate_praos_credentials``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.consensus.protocol.abstract import (
    Comparing,
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
)

if TYPE_CHECKING:
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.protocol.hotkey import HotKey
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.crypto.kes import KesSecretKey
    from vibe.cardano.ledger.core.base_types import Nonce
    from vibe.cardano.ledger.core.keys import VKey
    from vibe.cardano.protocol.praos.header import OCert

__haskell_api__ = "Ouroboros.Consensus.Protocol.Praos.Common"

__all__ = [
    "HigherOCert",
    "MaxMajorProtVer",
    "OpCertCounters",
    "PRAOS_CHAIN_ORDER",
    "PraosChainOrder",
    "PraosCanBeLeader",
    "PraosCredentialsSource",
    "PraosCredentialsUnsound",
    "PraosNonces",
    "PraosReasonForSwitch",
    "PraosTiebreakerView",
    "RestrictedVRFTiebreaker",
    "UNRESTRICTED_VRF_TIEBREAKER",
    "UnrestrictedVRFTiebreaker",
    "VRFTiebreak",
    "VRFTiebreakerFlavor",
    "compare_praos",
    "compare_tiebreaker_views",
    "instantiate_praos_credentials",
    "prefer_candidate",
]


@dataclass(frozen=True, slots=True, order=True)
class MaxMajorProtVer:
    """The largest **ledger** major protocol version this node supports.

    Once the ledger's protocol version exceeds it, every header fails the
    ``ObsoleteNode`` envelope check. For cardano-node 11.2.4 it is 11, or 12 with
    ``ExperimentalHardForksEnabled``.

    Haskell: ``newtype MaxMajorProtVer = MaxMajorProtVer {getMaxMajorProtVer :: Version}`` (C:72-76).
    """

    get_max_major_prot_ver: Version


@dataclass(frozen=True, slots=True)
class PraosTiebreakerView:
    """The view of a chain tip used to break ties between chains of equal length.

    Haskell: ``data PraosTiebreakerView c`` (C:83-89).

    Attributes:
        ptv_slot_no: ``ptvSlotNo``.
        ptv_issuer: ``ptvIssuer``: the issuer's cold verification key.
        ptv_issue_no: ``ptvIssueNo``: the opcert issue number (``Word64``).
        ptv_tie_break_vrf: ``ptvTieBreakVRF``: the VRF output (``OutputVRF``).
    """

    ptv_slot_no: int
    ptv_issuer: VKey
    ptv_issue_no: int
    ptv_tie_break_vrf: bytes


@dataclass(frozen=True, slots=True)
class HigherOCert:
    """Same issuer and slot; the candidate's opcert issue number is higher.

    Haskell: constructor ``HigherOCert (Comparing Word64)`` of ``PraosReasonForSwitch`` (C:92).
    """

    comparing: Comparing[int]


@dataclass(frozen=True, slots=True)
class VRFTiebreak:
    """The candidate's tiebreak VRF output is lower.

    Haskell: constructor ``VRFTiebreak (Comparing (OutputVRF (VRF c)))`` of
    ``PraosReasonForSwitch`` (C:93).
    """

    comparing: Comparing[bytes]


type PraosReasonForSwitch = HigherOCert | VRFTiebreak
"""Haskell: ``data PraosReasonForSwitch c`` (C:91-94)."""


@dataclass(frozen=True, slots=True)
class UnrestrictedVRFTiebreaker:
    """Always compare the VRF tiebreakers (every era before Conway).

    Haskell: constructor ``UnrestrictedVRFTiebreaker`` of ``VRFTiebreakerFlavor`` (C:98-103).
    """


@dataclass(frozen=True, slots=True)
class RestrictedVRFTiebreaker:
    """Compare the VRF tiebreakers only when the slots differ by at most ``max_dist``.

    Conway and later use ``RestrictedVRFTiebreaker 5`` (``shelleyVRFTiebreakerFlavor``,
    vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs:87-93).

    Haskell: constructor ``RestrictedVRFTiebreaker SlotNo`` of ``VRFTiebreakerFlavor`` (C:104-120).
    """

    max_dist: int


type VRFTiebreakerFlavor = UnrestrictedVRFTiebreaker | RestrictedVRFTiebreaker
"""Haskell: ``data VRFTiebreakerFlavor`` (C:97-122)."""

UNRESTRICTED_VRF_TIEBREAKER = UnrestrictedVRFTiebreaker()
"""The single value of the nullary constructor ``UnrestrictedVRFTiebreaker`` (C:98-103)."""


def _compare_output_vrf(a: bytes, b: bytes) -> int:
    """``compare`` of two ``OutputVRF`` values.

    ``OutputVRF`` derives ``Ord`` from its ``ByteArray``
    (vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/VRF/Class.hs:253-254),
    whose ``Ord`` (GHC base ``Data.Array.Byte``) compares the lengths first and
    then the bytes (``compareByteArrays``). Decoded outputs are always 64 bytes,
    so in practice it is the byte order, i.e. big-endian numeric order.
    """
    ka, kb = (len(a), a), (len(b), b)
    return -1 if ka < kb else (1 if ka > kb else 0)


def compare_praos(
    flavor: VRFTiebreakerFlavor, ours: PraosTiebreakerView, cand: PraosTiebreakerView
) -> ShouldSwitchOutcome[PraosReasonForSwitch]:
    """Compare two tips of equal block number.

    Same issuer and slot: the higher opcert issue number wins (a lower one
    keeps ours). Otherwise, including equal issue numbers, the lower tiebreak
    VRF wins (``Down`` on ``ptvTieBreakVRF``), and under
    ``RestrictedVRFTiebreaker`` the VRFs are compared only when the slots are
    at most ``max_dist`` apart; with no comparison it is ``ShouldNotSwitch EQ``.

    The issue-number comparison is armed only for the same issuer **and** the
    same slot; it runs first. When it is not armed, or the issue numbers are
    equal, the VRF comparison decides if it is armed (always under
    ``UnrestrictedVRFTiebreaker``; under ``RestrictedVRFTiebreaker`` only when
    the slots are at most ``max_dist`` apart), else ``ShouldNotSwitch EQ``.
    The case table follows the ``case`` of ``comparePraos`` line by line (C:130-151).

    Haskell: ``comparePraos`` (C:125-168).
    """
    issue_no_armed = ours.ptv_slot_no == cand.ptv_slot_no and ours.ptv_issuer == cand.ptv_issuer
    if issue_no_armed and ours.ptv_issue_no < cand.ptv_issue_no:
        return ShouldSwitch(HigherOCert(Comparing(ours.ptv_issue_no, cand.ptv_issue_no)))
    if issue_no_armed and ours.ptv_issue_no > cand.ptv_issue_no:
        return ShouldNotSwitch(1)
    # Issue numbers not armed, or armed and equal (C:139-151).
    if isinstance(flavor, RestrictedVRFTiebreaker):
        # slotDist (C:162-166): slot numbers are unsigned; abs is the same.
        vrf_armed = abs(ours.ptv_slot_no - cand.ptv_slot_no) <= flavor.max_dist
    else:
        vrf_armed = True
    if not vrf_armed:
        return ShouldNotSwitch(0)
    # (compare `on` Down . ptvTieBreakVRF) ours cand: GT when ours is lower.
    vrf_order = _compare_output_vrf(ours.ptv_tie_break_vrf, cand.ptv_tie_break_vrf)
    if vrf_order < 0:
        return ShouldNotSwitch(1)
    if vrf_order == 0:
        return ShouldNotSwitch(0)
    return ShouldSwitch(VRFTiebreak(Comparing(ours.ptv_tie_break_vrf, cand.ptv_tie_break_vrf)))


def compare_tiebreaker_views(a: PraosTiebreakerView, b: PraosTiebreakerView) -> int:
    """The total ``Ord`` of tiebreaker views: ``comparePraos`` with the unrestricted flavor.

    Returns ``-1`` (``LT``, i.e. ``b`` is preferred), ``0`` or ``1``.

    Haskell: ``instance Ord (PraosTiebreakerView c)`` (C:181-185).
    """
    outcome = compare_praos(UNRESTRICTED_VRF_TIEBREAKER, a, b)
    return -1 if isinstance(outcome, ShouldSwitch) else outcome.ordering


def prefer_candidate(
    flavor: VRFTiebreakerFlavor, ours: PraosTiebreakerView, cand: PraosTiebreakerView
) -> ShouldSwitchOutcome[PraosReasonForSwitch]:
    """The Praos ``ChainOrder``: ``preferCandidate cfg ours cand = comparePraos cfg ours cand``.

    Not transitive under ``RestrictedVRFTiebreaker`` (the Haddock note on the
    ``ChainOrder`` instance, C:187-270).

    Haskell: ``instance ChainOrder (PraosTiebreakerView c)`` (C:267-270).
    """
    return compare_praos(flavor, ours, cand)


class PraosChainOrder:
    """The ``ChainOrder (PraosTiebreakerView c)`` instance as a value.

    Pass :data:`PRAOS_CHAIN_ORDER` to
    :func:`vibe.cardano.consensus.protocol.abstract.prefer_candidate_select_view`
    to get ``preferCandidate`` on ``SelectView (Praos c)``.

    Haskell: ``instance ChainOrder (PraosTiebreakerView c)`` (C:267-270).
    """

    __slots__ = ()

    def prefer_candidate(
        self, cfg: VRFTiebreakerFlavor, ours: PraosTiebreakerView, cand: PraosTiebreakerView
    ) -> ShouldSwitchOutcome[PraosReasonForSwitch]:
        """Haskell: ``preferCandidate cfg ours cand = comparePraos cfg ours cand`` (C:270)."""
        return compare_praos(cfg, ours, cand)


PRAOS_CHAIN_ORDER = PraosChainOrder()
"""The single :class:`PraosChainOrder`.

Haskell: ``instance ChainOrder (PraosTiebreakerView c)`` (C:267-270).
"""


@dataclass(frozen=True, slots=True)
class PraosCredentialsUnsound:
    """Forging credentials given directly: an opcert and a KES signing key read from a file.

    Haskell: constructor ``PraosCredentialsUnsound`` of ``PraosCredentialsSource`` (C:293-294).

    Attributes:
        ocert: The operational certificate.
        sign_key: The KES signing key (``UnsoundPureSignKeyKES``).
    """

    ocert: OCert
    sign_key: KesSecretKey


type PraosCredentialsSource = PraosCredentialsUnsound
"""Haskell: ``data PraosCredentialsSource c`` (C:287-297).

Only ``PraosCredentialsUnsound``: ``PraosCredentialsAgent`` (the KES agent) is NEW.
"""


@dataclass(frozen=True, slots=True)
class PraosCanBeLeader:
    """What a node needs to be able to lead: its cold key, VRF key and KES credentials.

    Haskell: ``data PraosCanBeLeader c`` (C:272-278).

    Attributes:
        praos_can_be_leader_cold_ver_key: The pool's cold verification key.
        praos_can_be_leader_sign_key_vrf: The VRF signing key.
        praos_can_be_leader_credentials_source: Where the opcert and KES key come from.
    """

    praos_can_be_leader_cold_ver_key: VKey
    praos_can_be_leader_sign_key_vrf: bytes
    praos_can_be_leader_credentials_source: PraosCredentialsSource


def instantiate_praos_credentials(
    max_kes_evolutions: int, source: PraosCredentialsSource
) -> HotKey:
    """Build the ``HotKey`` from the credentials, starting at the opcert's KES period.

    Haskell: ``instantiatePraosCredentials`` (C:310-326; the agent case C:327-330 is NEW):
    ``mkHotKey ocert sk (ocertKESPeriod ocert) maxKESEvolutions``. The key is
    taken to be at evolution 0, as a ``node key-gen-KES`` file is.
    """
    from vibe.cardano.consensus.protocol.hotkey import mk_hot_key

    return mk_hot_key(source.ocert, source.sign_key, source.ocert.kes_period, max_kes_evolutions)


@dataclass(frozen=True, slots=True)
class PraosNonces:
    """The nonces the node's queries report (``query protocol-state``).

    Haskell: ``data PraosNonces`` (C:333-342).
    """

    candidate_nonce: Nonce
    epoch_nonce: Nonce
    evolving_nonce: Nonce
    lab_nonce: Nonce
    previous_lab_nonce: Nonce


type OpCertCounters = Mapping[KeyHash, int]
"""Issuer key hash to last opcert issue number: ``Map (KeyHash BlockIssuer) Word64``.

Haskell: the result type of ``getOpCertCounters`` of ``class PraosProtocolSupportsNode`` (C:350-355).
"""
