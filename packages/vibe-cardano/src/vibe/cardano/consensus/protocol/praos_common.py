"""Things common to the Praos protocols: contract for ``Ouroboros.Consensus.Protocol.Praos.Common``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It holds the
Praos chain order (``comparePraos`` with the per-era ``VRFTiebreakerFlavor``),
``MaxMajorProtVer``, the forging credentials ``PraosCanBeLeader`` and the
``PraosNonces`` view used by the node's queries.

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), ``C`` =
vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Common.hs.

**The restricted chain order is not transitive** (C:213-228). Whether to
switch is decided by :func:`prefer_candidate`, pairwise, exactly where Haskell
calls ``preferCandidate``. The total ``Ord`` (:func:`compare_tiebreaker_views`,
always unrestricted) is only for sorting candidates, as Haskell's ChainSel and
BlockFetch do; it never decides a switch.

Not mirrored, with the reason: ``PraosCredentialsAgent`` (C:296-297) and the
``KESAgentContext`` path of ``instantiatePraosCredentials`` (C:327-330): the
KES agent is NEW (plan §7.2, kes-agent).

Python representation: ``OutputVRF`` is ``bytes`` (the VRF output, compared as
an unsigned big-endian number, i.e. byte-lexicographically, as
``Ord (OutputVRF v)`` does); ``Ordering`` is ``-1``/``0``/``1``.

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``Version`` (an ``int`` major protocol version) and ``Nonce`` (m7.4.0a
``ledger.core.base_types``, PR #161); ``VKey``, ``KeyHash`` (m7.1.0
``ledger.core.keys``); ``OCert`` (m7.1.0 ``protocol.praos.header``);
``KesSecretKey`` (m7.1.0 ``crypto.kes``). The VRF signing key is ``bytes``, as
in m7.1.0 ``crypto.vrf``.

Filled in by plan modules 3.5 (``m7.3.5-praos-chain-order``: chain order) and
3.10 (``m7.3.10-hotkey``: ``instantiate_praos_credentials``: done).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.consensus.protocol.abstract import Comparing, ShouldSwitchOutcome

if TYPE_CHECKING:
    from vibe.cardano.consensus.protocol.hotkey import HotKey

__haskell_api__ = "Ouroboros.Consensus.Protocol.Praos.Common"

_CHAIN_ORDER = "m7.3.5-praos-chain-order"

__all__ = [
    "HigherOCert",
    "MaxMajorProtVer",
    "OpCertCounters",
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

    Conway and later use ``RestrictedVRFTiebreaker 5``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs:87-93).

    Haskell: constructor ``RestrictedVRFTiebreaker SlotNo`` of ``VRFTiebreakerFlavor`` (C:104-120).
    """

    max_dist: int


type VRFTiebreakerFlavor = UnrestrictedVRFTiebreaker | RestrictedVRFTiebreaker
"""Haskell: ``data VRFTiebreakerFlavor`` (C:97-122)."""

UNRESTRICTED_VRF_TIEBREAKER = UnrestrictedVRFTiebreaker()
"""The single value of the nullary constructor ``UnrestrictedVRFTiebreaker`` (C:98-103)."""


def compare_praos(
    flavor: VRFTiebreakerFlavor, ours: PraosTiebreakerView, cand: PraosTiebreakerView
) -> ShouldSwitchOutcome[PraosReasonForSwitch]:
    """Compare two tips of equal block number.

    Same issuer and slot: the higher opcert issue number wins (a lower one
    keeps ours). Otherwise, including equal issue numbers, the lower tiebreak
    VRF wins (``Down`` on ``ptvTieBreakVRF``), and under
    ``RestrictedVRFTiebreaker`` the VRFs are compared only when the slots are
    at most ``max_dist`` apart; with no comparison it is ``ShouldNotSwitch EQ``.

    Haskell: ``comparePraos`` (C:125-168).
    """
    raise NotImplementedError(_CHAIN_ORDER)


def compare_tiebreaker_views(a: PraosTiebreakerView, b: PraosTiebreakerView) -> int:
    """The total ``Ord`` of tiebreaker views: ``comparePraos`` with the unrestricted flavor.

    Returns ``-1`` (``LT``, i.e. ``b`` is preferred), ``0`` or ``1``.

    Haskell: ``instance Ord (PraosTiebreakerView c)`` (C:181-185).
    """
    raise NotImplementedError(_CHAIN_ORDER)


def prefer_candidate(
    flavor: VRFTiebreakerFlavor, ours: PraosTiebreakerView, cand: PraosTiebreakerView
) -> ShouldSwitchOutcome[PraosReasonForSwitch]:
    """The Praos ``ChainOrder``: ``preferCandidate cfg ours cand = comparePraos cfg ours cand``.

    Not transitive under ``RestrictedVRFTiebreaker`` (C:213-228).

    Haskell: ``instance ChainOrder (PraosTiebreakerView c)`` (C:267-270).
    """
    raise NotImplementedError(_CHAIN_ORDER)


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
