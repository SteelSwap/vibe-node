"""The trusted-state rule (M7.7.17a): ``outboundConnectionsState`` and friends.

Hand-traced from the Haskell at the pins (not Haskell answers; the frozen
answers are M7.0.16's T1(d) vectors, consumed by
``tests/conformance/genesis/test_outbound_connections_state_vectors.py``):

* ``CGT`` = ouroboros-network cardano-diffusion
  ``Cardano/Network/PeerSelection/Governor/Types.hs`` (``outboundConnectionsState``
  :59-118, ``readAssociationMode`` :179-203);
* ``GT`` = ouroboros-network ``Ouroboros/Network/PeerSelection/Governor/Types.hs``
  (``peerSelectionStateToView`` :1300-1320);
* ``XRP`` = cardano-diffusion ``Cardano/Network/PeerSelection/ExtraRootPeers.hs:83-104``;
* ``CLRP`` = cardano-diffusion ``Cardano/Network/PeerSelection/State/LocalRootPeers.hs:56-64``;
* ``NODE`` = consensus ``Ouroboros/Consensus/Node.hs:621-625``.
"""

from __future__ import annotations

import itertools

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.governor.outbound_state import (
    OutboundConnectionsState,
    OutboundStateView,
    outbound_connections_state,
    outbound_state_view,
    read_association_mode,
    trustable_keys_set,
    update_outbound_connections_state,
)
from vibe.cardano.network.peer_selection.governor.types import AssociationMode
from vibe.cardano.node.configuration import ConsensusMode, DiffusionMode
from vibe.cardano.node.topology import (
    After,
    Always,
    DontUseBootstrapPeers,
    DontUseLedgerPeers,
    LocalRootConfig,
    PeerAdvertise,
    PeerTrustable,
    Provenance,
    RelayAccessDomain,
    UseBootstrapPeers,
    UseLedgerPeers,
)
from vibe.core.stm import TVar, atomically

TRUSTED = OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS
UNTRUSTED = OutboundConnectionsState.UNTRUSTED_STATE
LRO = AssociationMode.LOCAL_ROOTS_ONLY
UNR = AssociationMode.UNRESTRICTED
GENESIS = ConsensusMode.GENESIS_MODE
PRAOS = ConsensusMode.PRAOS_MODE
NO_BOOT = DontUseBootstrapPeers()
BOOT = UseBootstrapPeers((RelayAccessDomain("boot.example.", 3001),))


def _cfg(trustable: bool) -> LocalRootConfig:
    return LocalRootConfig(
        peer_advertise=PeerAdvertise.DO_NOT_ADVERTISE_PEER,
        diffusion_mode=DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
        local_provenance=Provenance.OUTBOUND,
        extra_local_root_flags=(
            PeerTrustable.IS_TRUSTABLE if trustable else PeerTrustable.IS_NOT_TRUSTABLE
        ),
    )


LOCAL_ROOTS = {"t1": _cfg(True), "t2": _cfg(True), "u1": _cfg(False)}


def _view(
    established: set[str] = frozenset(),
    active_blp: int = 0,
    est_boot: set[str] = frozenset(),
    act_boot: set[str] = frozenset(),
) -> OutboundStateView[str]:
    return OutboundStateView(
        established_peers=frozenset(established),
        active_big_ledger_peers=active_blp,
        established_bootstrap_peers=frozenset(est_boot),
        active_bootstrap_peers=frozenset(act_boot),
    )


def _ocs(mode, view, consensus=GENESIS, flag=NO_BOOT, minimum=5):  # noqa: ANN001, ANN202
    return outbound_connections_state(mode, view, LOCAL_ROOTS, consensus, flag, minimum)


# ---------------------------------------------------------------------------
# trustableKeysSet (CLRP:56-64)
# ---------------------------------------------------------------------------


def test_trustable_keys_set() -> None:
    assert trustable_keys_set(LOCAL_ROOTS) == {"t1", "t2"}
    assert trustable_keys_set({}) == frozenset()


# ---------------------------------------------------------------------------
# readAssociationMode (CGT:179-203)
# ---------------------------------------------------------------------------


def _mode(ledger, sharing, boot) -> AssociationMode:  # noqa: ANN001
    return atomically(lambda tx: read_association_mode(tx, lambda _tx: ledger, sharing, boot))


def test_local_roots_only_needs_all_three_off() -> None:
    """CGT:197-199: ``(DontUseLedgerPeers, PeerSharingDisabled, DontUseBootstrapPeers)``."""
    assert _mode(DontUseLedgerPeers(), PeerSharing.DISABLED, NO_BOOT) is LRO


def test_an_empty_bootstrap_list_is_local_roots_only() -> None:
    """CGT:200-202: ``UseBootstrapPeers config`` with ``null config``."""
    assert _mode(DontUseLedgerPeers(), PeerSharing.DISABLED, UseBootstrapPeers(())) is LRO


@pytest.mark.parametrize(
    ("ledger", "sharing", "boot"),
    [
        (UseLedgerPeers(Always()), PeerSharing.DISABLED, NO_BOOT),
        # A slot not reached yet still counts: only the constructor is read.
        (UseLedgerPeers(After(10**12)), PeerSharing.DISABLED, NO_BOOT),
        (DontUseLedgerPeers(), PeerSharing.ENABLED, NO_BOOT),
        (DontUseLedgerPeers(), PeerSharing.DISABLED, BOOT),
        (UseLedgerPeers(Always()), PeerSharing.ENABLED, BOOT),
    ],
)
def test_anything_else_is_unrestricted(ledger, sharing, boot) -> None:  # noqa: ANN001
    """CGT:203: ``_ -> Unrestricted``."""
    assert _mode(ledger, sharing, boot) is UNR


def test_the_ledger_peers_flag_is_read_in_the_transaction() -> None:
    """``readUseLedgerPeers`` is an STM action (CGT:186, :195): a topology reload's
    new value is what the classification sees.
    """
    var = TVar(DontUseLedgerPeers())

    def mode() -> AssociationMode:
        return atomically(
            lambda tx: read_association_mode(
                tx, lambda t: t.read(var), PeerSharing.DISABLED, NO_BOOT
            )
        )

    assert mode() is LRO
    atomically(lambda tx: tx.write(var, UseLedgerPeers(Always())))
    assert mode() is UNR


# ---------------------------------------------------------------------------
# outboundConnectionsState (CGT:59-118)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("established", "expected"),
    [
        (set(), TRUSTED),  # the empty set is a subset
        ({"t1"}, TRUSTED),
        ({"t1", "t2"}, TRUSTED),
        ({"t1", "u1"}, UNTRUSTED),  # an untrustable local root breaks it
        ({"t1", "public"}, UNTRUSTED),
    ],
)
def test_local_roots_only_row(established: set[str], expected: OutboundConnectionsState) -> None:
    """CGT:85-92, in every consensus mode and whatever the bootstrap flag."""
    for consensus, flag in itertools.product((GENESIS, PRAOS), (NO_BOOT, BOOT)):
        assert _ocs(LRO, _view(established), consensus, flag) is expected


def test_local_roots_only_ignores_big_ledger_peers_count() -> None:
    assert _ocs(LRO, _view({"public"}, active_blp=100)) is UNTRUSTED


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (_view({"b1"}, est_boot={"b1"}, act_boot={"b1"}), TRUSTED),
        (_view({"b1", "t1"}, est_boot={"b1"}, act_boot={"b1"}), TRUSTED),
        # established but none active: not trusted (CGT:100)
        (_view({"b1", "t1"}, est_boot={"b1"}), UNTRUSTED),
        (_view({"t1"}), UNTRUSTED),
        (_view(set()), UNTRUSTED),
        # another peer established (CGT:98)
        (_view({"b1", "public"}, est_boot={"b1"}, act_boot={"b1"}), UNTRUSTED),
        (_view({"b1", "u1"}, est_boot={"b1"}, act_boot={"b1"}), UNTRUSTED),
    ],
)
def test_bootstrap_row(view: OutboundStateView[str], expected: OutboundConnectionsState) -> None:
    """CGT:95-104, in both consensus modes (GenesisMode's topology parse drops
    bootstrap peers, so the row is reached in Praos mode in practice).
    """
    for consensus in (GENESIS, PRAOS):
        assert _ocs(UNR, view, consensus, BOOT) is expected


def test_bootstrap_row_matches_an_empty_list() -> None:
    """``UseBootstrapPeers {}`` matches any list (CGT:95); with ledger peers on, an
    empty list is Unrestricted and lands here, untrusted for lack of an active one.
    """
    assert _ocs(UNR, _view(), PRAOS, UseBootstrapPeers(())) is UNTRUSTED


def test_unrestricted_praos_without_bootstrap_is_never_trusted() -> None:
    """CGT:107-108, even with every peer a trustable local root and big ledger peers."""
    assert _ocs(UNR, _view({"t1"}, active_blp=100), PRAOS, NO_BOOT) is UNTRUSTED
    assert _ocs(UNR, _view(), PRAOS, NO_BOOT) is UNTRUSTED


@pytest.mark.parametrize(
    ("active_blp", "minimum", "expected"),
    [(5, 5, TRUSTED), (6, 5, TRUSTED), (4, 5, UNTRUSTED), (0, 0, TRUSTED), (0, 1, UNTRUSTED)],
)
def test_genesis_row(active_blp: int, minimum: int, expected: OutboundConnectionsState) -> None:
    """CGT:111-116: ``activeNumBigLedgerPeers >= minNumberOfBigLedgerPeers``; the
    other established peers do not matter.
    """
    view = _view({"public", "u1"}, active_blp=active_blp)
    assert _ocs(UNR, view, GENESIS, NO_BOOT, minimum) is expected


# ---------------------------------------------------------------------------
# The view (GT:1300-1320, XRP:83-104)
# ---------------------------------------------------------------------------


def test_view_excludes_big_ledger_peers_from_established() -> None:
    """GT:1315/:1319: ``viewEstablishedPeers`` is established minus established big
    ledger peers, so an established big ledger peer never breaks the subset rows.
    """
    view = outbound_state_view(
        established={"t1", "blp1", "blp2", "b1"},
        active={"blp1", "b1"},
        big_ledger_peers={"blp1", "blp2", "blp3"},
        bootstrap_peers={"b1", "b2"},
    )
    assert view == OutboundStateView(
        established_peers=frozenset({"t1", "b1"}),
        active_big_ledger_peers=1,
        established_bootstrap_peers=frozenset({"b1"}),
        active_bootstrap_peers=frozenset({"b1"}),
    )
    assert _ocs(LRO, outbound_state_view({"t1", "blp1"}, set(), {"blp1"}, set())) is TRUSTED


def test_active_big_ledger_peers_must_be_established() -> None:
    """GT:1320: ``establishedBigLedgerPeersSet ∩ activePeers``."""
    view = outbound_state_view(set(), {"blp1"}, {"blp1"}, set())
    assert view.active_big_ledger_peers == 0


# ---------------------------------------------------------------------------
# The kernel write (NODE:621-625)
# ---------------------------------------------------------------------------


def test_update_writes_only_on_change() -> None:
    var = TVar(UNTRUSTED)
    atomically(lambda tx: update_outbound_connections_state(tx, var, UNTRUSTED))
    version = var._version  # noqa: SLF001
    atomically(lambda tx: update_outbound_connections_state(tx, var, UNTRUSTED))
    assert var._version == version  # noqa: SLF001
    atomically(lambda tx: update_outbound_connections_state(tx, var, TRUSTED))
    assert atomically(lambda tx: tx.read(var)) is TRUSTED
    assert var._version != version  # noqa: SLF001
