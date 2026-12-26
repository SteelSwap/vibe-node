"""``vibe.cardano.node.topology`` against cardano-node 11.2.4 (M7.2.10a).

The golden ``tests/conformance/vectors/node/topology/network_config.json`` was
recorded by ``python -m vibe.tools.oracle.topology_oracle``: the 11.2.4 release
binary was started once per case of
:data:`vibe.tools.oracle.topology_oracle.CASES` and printed either

* its ``NetworkConfig`` startup trace: ``producerAddresses`` of the topology
  ``readTopologyFile`` returned, its ``useLedgerPeers`` and its peer snapshot
  path (cardano-node cardano-node/src/Cardano/Node/Run.hs:366-376; rendered by
  ``forMachine``, Cardano/Node/Tracing/Tracers/Startup.hs:233-242), with the
  ``NetworkConfigUpdateWarning``/``Info`` traces ``readTopologyFile`` emits
  before it (Cardano/Node/Configuration/TopologyP2P.hs:66-108); or
* the ``cardano-node: Cardano.Node.Configuration.TopologyP2P.readTopologyFile:
  <Left text>`` line of ``readTopologyFileOrError`` (TopologyP2P.hs:145-151).

Each case's file is rebuilt here with
:func:`~vibe.tools.oracle.topology_oracle.write_case`, vibe reads it, and the
result is rendered with the same ``ToJSON`` instances the trace uses (below,
each cited) and compared field for field.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node import topology as t
from vibe.cardano.node.configuration import (
    ConsensusMode,
    DiffusionMode,
    KESAgentSocketPath,
    NodeConfiguration,
    ProtocolFilepaths,
)

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "tests/conformance/vectors/node/topology/network_config.json"

oracle = pytest.importorskip("vibe.tools.oracle.topology_oracle")

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

_HASKELL_PREFIX = "cardano-node: Cardano.Node.Configuration.TopologyP2P.readTopologyFile: "
_HANDLER_JSON = (
    "Is your topology file formatted correctly? Expecting P2P Topology file format. "
    "The port and valency fields should be numerical. If you specified the correct "
    "topology file make sure that you correctly setup EnableP2P configuration flag. "
)


def _golden() -> dict[str, Any]:
    if not GOLDEN.exists():
        pytest.skip(f"{GOLDEN.name} not recorded")
    return json.loads(GOLDEN.read_text())["cases"]


CASES: dict[str, Any] = json.loads(GOLDEN.read_text())["cases"] if GOLDEN.exists() else {}


# ---------------------------------------------------------------------------
# A NodeConfiguration with only the fields readTopologyFile reads
# ---------------------------------------------------------------------------

_NO_FILES = ProtocolFilepaths(
    byron_cert_file=None,
    byron_key_file=None,
    shelley_kes_source=None,
    shelley_vrf_file=None,
    shelley_cert_file=None,
    shelley_bulk_creds_file=None,
)


def _nc(topology_file: str, mode: ConsensusMode, producer: bool = False) -> NodeConfiguration:
    """A ``NodeConfiguration`` whose ``ncTopologyFile``, ``ncConsensusMode`` and
    ``ncProtocolFiles`` are set (TopologyP2P.hs:57); no other field is read.
    """
    files = dataclasses.replace(_NO_FILES, shelley_vrf_file="vrf.skey") if producer else _NO_FILES
    fields = {f.name: None for f in dataclasses.fields(NodeConfiguration)}
    fields.update(topology_file=topology_file, consensus_mode=mode, protocol_files=files)
    return NodeConfiguration(**fields)


# ---------------------------------------------------------------------------
# The trace's ToJSON instances, for rendering vibe's result
# ---------------------------------------------------------------------------


def _rap_json(rap: t.RelayAccessPoint) -> dict[str, Any]:
    """``ToJSON RelayAccessPoint`` (ouroboros-network api/lib/Ouroboros/Network/
    PeerSelection/RelayAccessPoint.hs:108-122): ``show ip`` for an address.
    """
    if isinstance(rap, t.RelayAccessDomain):
        return {"address": rap.domain, "port": rap.port}
    if isinstance(rap, t.RelayAccessSRVDomain):
        return {"address": rap.domain}
    return {"address": t.show_ip(rap.ip), "port": rap.port}


def _lrc_json(c: t.LocalRootConfig) -> dict[str, Any]:
    """``ToJSON (LocalRootConfig extraFlags)`` (ouroboros-network orphan-instances/
    Ouroboros/Network/OrphanInstances.hs:470-485) with ``JSONField PeerTrustable``
    = ``peerTrustable`` (cardano-diffusion orphan-instances/Cardano/Network/
    OrphanInstances.hs:56-61); ``diffusionMode`` is ``show``.
    """
    return {
        "behindFirewall": c.local_provenance is t.Provenance.INBOUND,
        "diffusionMode": c.diffusion_mode.value,
        "peerAdvertise": c.peer_advertise is t.PeerAdvertise.DO_ADVERTISE_PEER,
        "peerTrustable": c.extra_local_root_flags is t.PeerTrustable.IS_TRUSTABLE,
    }


def _ledger_json(u: t.DontUseLedgerPeers | t.UseLedgerPeers) -> int:
    """``ToJSON UseLedgerPeers`` (OrphanInstances.hs:259-263)."""
    if isinstance(u, t.DontUseLedgerPeers):
        return -1
    return 0 if isinstance(u.after_slot, t.Always) else u.after_slot.slot_no


def network_config_json(nt: t.NetworkTopology, case_dir: Path) -> dict[str, Any]:
    """``forMachine (NetworkConfig ...)`` (Startup.hs:233-242) of Run.hs:371-376.

    A ``Map`` with a non-text key is a list of ``[key, value]`` pairs in key
    order (``ToJSONKey RelayAccessPoint`` is the default, OrphanInstances.hs:540).
    """
    local, public = t.producer_addresses(nt)
    snap = nt.peer_snapshot_path
    if snap is not None:
        snap = snap.replace(str(case_dir), "<cfg>")
    return {
        "kind": "NetworkConfig",
        "localRoots": [
            [hot, warm, [[_rap_json(k), _lrc_json(v)] for k, v in m.items()]]
            for hot, warm, m in local
        ],
        "peerSnapshotFile": snap,
        "publicRoots": [
            [_rap_json(k), v is t.PeerAdvertise.DO_ADVERTISE_PEER] for k, v in public.items()
        ],
        "useLedgerAfter": _ledger_json(nt.use_ledger_peers),
    }


def _trace_json(tr: t.NetworkConfigUpdateWarning | t.NetworkConfigUpdateInfo) -> dict[str, str]:
    """``forMachine`` of ``NetworkConfigUpdateWarning``/``Info`` (Startup.hs:227-232)."""
    return {"kind": type(tr).__name__, "message": tr.message}


# ---------------------------------------------------------------------------
# The goldens
# ---------------------------------------------------------------------------


def _run_vibe(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[t.NetworkTopology | str, list[Any], Path]:
    case = oracle.CASES[name]
    case_dir = tmp_path / name
    case_dir.mkdir()
    arg = oracle.write_case(case, case_dir)
    if case.relative:
        monkeypatch.chdir(case_dir)
    traces: list[Any] = []
    mode = ConsensusMode(case.mode)
    result = t.read_topology_file(_nc(str(arg), mode), tracer=traces.append)
    return result, traces, case_dir


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if c["traces"]])
def test_network_config_trace_matches_haskell(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Haskell started: vibe's topology renders to the same ``NetworkConfig`` trace,
    after the same ``readTopologyFile`` warnings, in the same order.
    """
    golden = _golden()[name]
    result, traces, case_dir = _run_vibe(name, tmp_path, monkeypatch)
    assert not isinstance(result, str), result
    ours = [_trace_json(tr) for tr in traces] + [network_config_json(result, case_dir)]
    theirs = [tr["data"] for tr in golden["traces"]]
    assert ours == theirs


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if not c["traces"]])
def test_refusal_matches_haskell(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Haskell refused: vibe returns the same ``Left`` text, character for character.

    Three JSON syntax errors (``syntax-truncated``, ``syntax-trailing-comma``,
    ``syntax-nan``) are strict xfails in tests/conformance/divergences/runtime.toml:
    aeson's ``Unexpected ..., expecting ...`` texts are not ported (gap
    "Networking — topology file: aeson's JSON syntax error texts",
    docs/specs/gaps/networking.md); :func:`test_refusal_prefix_matches_haskell`
    still holds for them.
    """
    ours, want, traces = _refusal(name, tmp_path, monkeypatch)
    assert ours == want
    assert traces == []


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if not c["traces"]])
def test_refusal_prefix_matches_haskell(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every refusal starts with the same Haskell handler text (``handlerJSON``,
    ``handlerBootstrap`` or ``createMsg`` of the ``IOException``, TopologyP2P.hs:
    110-138), so vibe refuses exactly the files Haskell refuses.
    """
    ours, want, _ = _refusal(name, tmp_path, monkeypatch)
    for prefix in (_HANDLER_JSON, "You seem to have not configured", _CREATE):
        if want.startswith(prefix):
            assert ours.startswith(prefix)
            break
    else:
        raise AssertionError(f"unexpected Haskell text {want!r}")


def _refusal(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, list[Any]]:
    golden = _golden()[name]
    assert golden["exit"] == 1
    haskell = golden["lines"][0]
    assert haskell.startswith(_HASKELL_PREFIX)
    result, traces, case_dir = _run_vibe(name, tmp_path, monkeypatch)
    assert isinstance(result, str), result
    return result.replace(str(case_dir), "<cfg>"), haskell[len(_HASKELL_PREFIX) :], traces


def test_golden_covers_the_spec_refusals() -> None:
    """The survey's five malformed topologies are all in the golden, refused."""
    golden = _golden()
    for name in (
        "local-missing-access-points",
        "valency-string",
        "bootstrap-empty-untrusted",
        "local-advertise-string",
        "public-missing-access-points",
    ):
        assert golden[name]["exit"] == 1 and not golden[name]["traces"]
    # A string port is not refused: the access point becomes an SRV domain
    # (RelayAccessPoint.hs:69-73), as the 11.2.4 node shows.
    ports = golden["ports"]["traces"][-1]["data"]["localRoots"][0][2]
    assert [{"address": "p3.example.org."}, ports[5][1]] in ports


# ---------------------------------------------------------------------------
# Branches the goldens cannot reach (block-producer warnings) and pure helpers
# ---------------------------------------------------------------------------

_CREATE = "Cardano.Node.Configuration.Topology.readTopologyFile: "


def _write(tmp_path: Path, obj: Any) -> str:
    p = tmp_path / "topology.json"
    p.write_text(json.dumps(obj))
    return str(p)


@pytest.mark.parametrize(
    ("mode", "obj", "expected"),
    [
        # TopologyP2P.hs:66-69: BP with ledger peers enabled.
        (
            ConsensusMode.PRAOS_MODE,
            {"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": 0},
            [("NetworkConfigUpdateWarning", "Use of ledger peers is not recommended for BP operation")],
        ),
        # :71-74 then :76-82 (Praos, BP): snapshot with ledger peers disabled.
        (
            ConsensusMode.PRAOS_MODE,
            {"localRoots": [], "publicRoots": [], "peerSnapshotFile": "s.json"},
            [
                (
                    "NetworkConfigUpdateInfo",
                    "Ledger peers and peer snapshot, although specified in the topology file, "
                    "are disabled in line with recommended BP operation",
                ),
                (
                    "NetworkConfigUpdateWarning",
                    "Peer snapshot file specified but topology disables ledger peers - ignoring "
                    "file. To turn off this message remove peerSnapshotFile from the topology file.",
                ),
            ],
        ),
        # :71-74 only (Genesis, BP): :90 and :95 are relay-only.
        (
            ConsensusMode.GENESIS_MODE,
            {"localRoots": [], "publicRoots": [], "peerSnapshotFile": "s.json"},
            [
                (
                    "NetworkConfigUpdateInfo",
                    "Ledger peers and peer snapshot, although specified in the topology file, "
                    "are disabled in line with recommended BP operation",
                )
            ],
        ),
        # :66-69 in Genesis mode, no snapshot: :95 is relay-only.
        (
            ConsensusMode.GENESIS_MODE,
            {"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": 5},
            [("NetworkConfigUpdateWarning", "Use of ledger peers is not recommended for BP operation")],
        ),
    ],
)  # fmt: skip
def test_block_producer_warnings(
    tmp_path: Path, mode: ConsensusMode, obj: Any, expected: list[tuple[str, str]]
) -> None:
    """``isBlockProducer = hasProtocolFile ncProtocolFiles`` (TopologyP2P.hs:143).

    Not in the golden: the node reads its credentials before the topology, so
    these need real keys; the expectations are transcribed from
    TopologyP2P.hs:66-87 (the ``createMsg`` prefix, :110-111).
    """
    traces: list[Any] = []
    nc = _nc(_write(tmp_path, obj), mode, producer=True)
    result = t.read_topology_file(nc, tracer=traces.append)
    assert not isinstance(result, str)
    assert [(type(x).__name__, x.message) for x in traces] == [
        (k, _CREATE + m) for k, m in expected
    ]


def test_block_producer_via_kes_source(tmp_path: Path) -> None:
    """Any protocol file makes a block producer (``hasProtocolFile``, Types.hs:190-204)."""
    nc = _nc(_write(tmp_path, {"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": 0}),
             ConsensusMode.PRAOS_MODE)  # fmt: skip
    files = dataclasses.replace(_NO_FILES, shelley_kes_source=KESAgentSocketPath("kes.sock"))
    traces: list[Any] = []
    t.read_topology_file(dataclasses.replace(nc, protocol_files=files), tracer=traces.append)
    assert len(traces) == 1


def test_read_without_tracer(tmp_path: Path) -> None:
    nc = _nc(_write(tmp_path, {"localRoots": [], "publicRoots": [], "bootstrapPeers": [
        {"address": "b.example.org", "port": 1}]}), ConsensusMode.GENESIS_MODE)  # fmt: skip
    result = t.read_topology_file(nc)
    assert not isinstance(result, str)
    assert result.extra_config == t.DontUseBootstrapPeers()


def test_parsed_topology_structure(tmp_path: Path) -> None:
    """The records ``readTopologyFile`` returns, field by field, for the ``rich`` case
    (whose ``producerAddresses`` the golden checks), in Praos mode.
    """
    case = oracle.CASES["rich"]
    arg = oracle.write_case(case, tmp_path)
    nt = t.read_topology_file(_nc(str(arg), ConsensusMode.PRAOS_MODE))
    assert not isinstance(nt, str)
    g0, g1, g2 = nt.local_root_peers_groups.groups
    assert g0 == t.LocalRootPeersGroup(
        local_roots=t.LocalRoots(
            root_config=t.RootConfig(
                root_access_points=(
                    t.RelayAccessDomain("relay-b.example.org.", 3001),
                    t.RelayAccessDomain("relay-a.example.org.", 3001),
                    t.RelayAccessDomain("relay-a.example.org.", 3000),
                    t.RelayAccessSRVDomain("_cardano._tcp.example.org."),
                ),
                root_advertise=t.PeerAdvertise.DO_ADVERTISE_PEER,
            ),
            provenance=t.Provenance.OUTBOUND,
        ),
        hot_valency=2,
        warm_valency=3,
        root_diffusion_mode=DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
        extra_flags=t.PeerTrustable.IS_TRUSTABLE,
    )
    assert g1.local_roots.provenance is t.Provenance.INBOUND
    assert g1.root_diffusion_mode is DiffusionMode.INITIATOR_ONLY_DIFFUSION_MODE
    assert g2.extra_flags is t.PeerTrustable.IS_NOT_TRUSTABLE
    assert len(nt.public_root_peers) == 3
    assert (
        nt.public_root_peers[1].public_roots.root_advertise
        is t.PeerAdvertise.DO_NOT_ADVERTISE_PEER
    )
    assert nt.use_ledger_peers == t.UseLedgerPeers(t.After(1000))
    assert nt.peer_snapshot_path is None
    assert nt.extra_config == t.DontUseBootstrapPeers()


def test_after_zero_is_not_always(tmp_path: Path) -> None:
    """``compare slot 0``: ``GT`` is ``After (floor slot)``, so 0.25 is ``After 0``,
    while 0 is ``Always`` (OrphanInstances.hs:250-257); the trace shows both as 0.
    """
    for slot, want in ((0.25, t.After(0)), (0, t.Always()), (2.9, t.After(2))):
        nt = t.read_topology_file(
            _nc(_write(tmp_path, {"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": slot}),
                ConsensusMode.PRAOS_MODE)
        )  # fmt: skip
        assert not isinstance(nt, str)
        assert nt.use_ledger_peers == t.UseLedgerPeers(want)


@pytest.mark.parametrize(
    ("bootstrap", "groups", "valid"),
    [
        (t.DontUseBootstrapPeers(), [], True),
        (t.UseBootstrapPeers((t.RelayAccessSRVDomain("b."),)), [], True),
        (t.UseBootstrapPeers(()), [], False),
        (t.UseBootstrapPeers(()), [(t.PeerTrustable.IS_TRUSTABLE, 0)], False),
        (t.UseBootstrapPeers(()), [(t.PeerTrustable.IS_NOT_TRUSTABLE, 1)], False),
        (t.UseBootstrapPeers(()), [(t.PeerTrustable.IS_NOT_TRUSTABLE, 1),
                                   (t.PeerTrustable.IS_TRUSTABLE, 1)], True),
    ],
)  # fmt: skip
def test_is_valid_trusted_peer_configuration(
    bootstrap: Any, groups: list[tuple[t.PeerTrustable, int]], valid: bool
) -> None:
    """Every branch of ``isValidTrustedPeerConfiguration`` (cardano-diffusion lib/
    Cardano/Network/Diffusion/Topology.hs:19-40).
    """
    lrpg = tuple(
        t.LocalRootPeersGroup(
            local_roots=t.LocalRoots(
                t.RootConfig(
                    tuple(t.RelayAccessDomain(f"r{i}.", 1) for i in range(n)),
                    t.PeerAdvertise.DO_NOT_ADVERTISE_PEER,
                ),
                t.Provenance.OUTBOUND,
            ),
            hot_valency=n,
            warm_valency=n,
            root_diffusion_mode=DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
            extra_flags=flag,
        )
        for flag, n in groups
    )
    nt = t.NetworkTopology(
        local_root_peers_groups=t.LocalRootPeersGroups(lrpg),
        public_root_peers=(),
        use_ledger_peers=t.DontUseLedgerPeers(),
        peer_snapshot_path=None,
        extra_config=bootstrap,
    )
    assert t.is_valid_trusted_peer_configuration(nt) is valid


def test_relay_access_point_order_and_equality() -> None:
    """Derived ``Ord``/``Eq`` of ``RelayAccessPoint`` (RelayAccessPoint.hs:40-44):
    constructor order first; iproute compares an IPv4 address with an IPv6 one
    as its IPv4-mapped form, so ``192.0.2.1`` equals ``::ffff:192.0.2.1``
    (measured: the ``rich`` and ``equal-keys`` goldens).
    """
    v4 = t.RelayAccessAddress(ipaddress.ip_address("192.0.2.1"), 1)
    mapped = t.RelayAccessAddress(ipaddress.ip_address("::ffff:192.0.2.1"), 1)
    assert v4 == mapped and hash(v4) == hash(mapped)
    assert t.RelayAccessDomain("z.", 1) < t.RelayAccessSRVDomain("a.") < v4
    assert t.RelayAccessAddress(ipaddress.ip_address("::1"), 9) < v4
    assert v4 < t.RelayAccessAddress(ipaddress.ip_address("2001:db8::"), 0)
    assert t.RelayAccessDomain("a.", 2) > t.RelayAccessDomain("a.", 1)
    assert sorted([v4, t.RelayAccessDomain("a.", 1)]) == [t.RelayAccessDomain("a.", 1), v4]


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("192.0.2.1", "192.0.2.1"),
        ("::", "::"),
        ("::1", "::1"),
        ("::ffff:192.0.2.1", "::ffff:192.0.2.1"),
        ("::192.0.2.9", "::192.0.2.9"),
        ("::0.0.255.255", "::ffff"),
        ("::0.1.0.0", "::0.1.0.0"),
        ("2001:DB8:0:0:1:0:0:1", "2001:db8::1:0:0:1"),
        ("2001:db8:0:0:0:0:2:1", "2001:db8::2:1"),
        ("2001:db8:0:1:1:1:1:1", "2001:db8:0:1:1:1:1:1"),
        ("1:2:3:4:5:6:7:8", "1:2:3:4:5:6:7:8"),
        ("2001:db8::", "2001:db8::"),
        ("1:0:0:2:0:0:0:3", "1:0:0:2::3"),
    ],
)
def test_show_ip(text: str, shown: str) -> None:
    """Iproute's ``show :: IP`` (``showIPv6``, RFC 5952 as glibc ``inet_ntop``);
    the first six rows are measured (``rich``, ``addresses``, ``address-zero-v6``).
    """
    assert t.show_ip(ipaddress.ip_address(text)) == shown


@pytest.mark.parametrize(
    ("directory", "path", "want"),
    [
        ("topology.json", "s.json", "./s.json"),
        ("/a/b/topology.json", "s.json", "/a/b/s.json"),
        ("/a/b/topology.json", "/abs/s.json", "/abs/s.json"),
        ("sub/t.json", "s.json", "sub/s.json"),
        ("/t.json", "s.json", "/s.json"),
        ("a//t.json", "s.json", "a/s.json"),
        ("a/", "s.json", "a/s.json"),
        ("/a/b/t.json", "", "/a/b"),
    ],
)
def test_peer_snapshot_path_is_relative_to_the_topology(
    directory: str, path: str, want: str
) -> None:
    """``adjustFilePaths (takeDirectory topologyFilePath </>)`` (TopologyP2P.hs:47-49,
    :102-103), with filepath's POSIX ``takeDirectory`` and ``</>``; the first four
    rows are measured (``snapshot-*`` goldens).
    """
    assert t.relative_to_topology(directory, path) == want


# ---------------------------------------------------------------------------
# M7.2.10b: the node reads --topology and dials its roots
# ---------------------------------------------------------------------------
#
# cardano-node's runNode reads the topology with readTopologyFileOrError
# (cardano-node/src/Cardano/Node/Run.hs:366-370) after the genesis files and
# the credentials (mkConsensusProtocol, :208-214) and before Node.run opens the
# database (:496). The peers vibe dials are the access points of
# producerAddresses (Run.hs:371), which the golden records as the
# NetworkConfig trace, plus the bootstrap peers when UseBootstrapPeers (the
# static-peers gap, docs/specs/gaps/networking.md).

DEVNET_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
_PRAOS_ACCEPTED = [
    n for n, c in CASES.items() if c["traces"] and c["exit"] == "running" and
    oracle.CASES[n].mode == "PraosMode"
]  # fmt: skip
_REFUSED = [n for n, c in CASES.items() if not c["traces"]]


def _dial_key(ap: dict[str, Any]) -> tuple[Any, ...]:
    """``Eq RelayAccessPoint`` on a traced access point. A domain always ends in
    ``.`` (``fullyQualified``, RelayAccessPoint.hs:85-87) and ``show ip`` never
    does; iproute's ``Eq IP`` makes an IPv4 address equal to its IPv4-mapped
    IPv6 spelling, so the two are one peer.
    """
    if ap["address"].endswith("."):
        return ("domain", ap["address"], ap["port"])
    ip = ipaddress.ip_address(ap["address"])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ("ip", int(ip), ip.version, ap["port"])


def _expected_peers(name: str, mode: str) -> list[tuple[str, int]]:
    """The peers vibe must dial for case ``name``, from Haskell's recorded
    ``NetworkConfig`` trace: every local-root group's access points in order,
    then the public roots, as ``ToJSON RelayAccessPoint`` printed them
    (RelayAccessPoint.hs:108-122: ``show ip`` for an address, the fully
    qualified domain for a name); then, outside Genesis mode, the file's
    ``bootstrapPeers``. SRV access points (no ``port``) cannot be dialled.
    Each peer once, first occurrence kept. A domain is dialled without aeson's
    trailing ``.`` (the OS resolver misses ``/etc/hosts`` names that end in one).

    The access points come from Haskell's trace, but the list is vibe's static
    stand-in for the governor (NET-15), not something Haskell computes. In
    particular it keeps the ``behindFirewall`` local roots, which Haskell never
    dials (``InboundConnectionNotFound``, ConnectionManager/Core.hs:1390-1397);
    see ``test_behind_firewall_roots_are_dialled_and_recorded``.
    """
    data = CASES[name]["traces"][-1]["data"]
    aps = [ap for _, _, group in data["localRoots"] for ap, _ in group]
    aps += [ap for ap, _ in data["publicRoots"]]
    raw = oracle.case_bytes(oracle.CASES[name])
    bootstrap = json.loads(raw).get("bootstrapPeers") if raw else None
    if mode == "PraosMode" and bootstrap:
        for bp in bootstrap:
            if "port" not in bp:
                aps.append({"address": bp["address"]})
                continue
            try:
                addr = t.show_ip(ipaddress.ip_address(bp["address"]))
            except ValueError:
                addr = bp["address"] if bp["address"].endswith(".") else bp["address"] + "."
            aps.append({"address": addr, "port": bp["port"]})
    out: list[tuple[str, int]] = []
    seen: set[tuple[Any, ...]] = set()
    for ap in aps:
        if "port" not in ap:
            continue
        key = _dial_key(ap)
        if key not in seen:
            seen.add(key)
            out.append((ap["address"].removesuffix("."), ap["port"]))
    return out


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if c["traces"]])
def test_outbound_peers_are_the_recorded_roots(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For every topology 11.2.4 accepted, the peers vibe dials are the access
    points of its recorded ``NetworkConfig`` trace, in order, once each, plus
    the bootstrap peers (none in Genesis mode, where readTopologyFile drops them).
    ``behindFirewall`` roots included: a recorded divergence (NET-15), as
    Haskell only reuses their inbound connection (Core.hs:1390-1397).
    """
    from vibe.cardano.node.__main__ import topology_peers

    result, _, _ = _run_vibe(name, tmp_path, monkeypatch)
    assert not isinstance(result, str), result
    peers = [(p.host, p.port) for p in topology_peers(result)]
    assert peers == _expected_peers(name, oracle.CASES[name].mode)


_BEHIND_FIREWALL_RECORD = (
    "Local roots with `behindFirewall` are dialled, where Haskell only reuses "
    "their inbound connection"
)


@pytest.mark.parametrize("name", ["rich", "rich-genesis"])
def test_behind_firewall_roots_are_dialled_and_recorded(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local root with ``behindFirewall: true`` has ``Provenance`` ``Inbound``
    (ouroboros-network orphan-instances/Ouroboros/Network/OrphanInstances.hs:
    152-156). The governor hands that provenance to the connection manager
    (``localRootConnectionProvenance``, PeerSelection/Governor/
    EstablishedPeers.hs:221-227), and ``acquireOutboundConnectionImpl`` will not
    open a new connection for it (``InboundConnectionNotFound``, framework/lib/
    Ouroboros/Network/ConnectionManager/Core.hs:1390-1397): Haskell only reuses
    the peer's own inbound connection. vibe has no duplex-connection reuse, so
    it dials these roots too: a recorded part of the static-peers divergence
    (NET-15). This test pins both halves: the roots 11.2.4 traced as
    ``behindFirewall`` are among the peers vibe dials, and the gap entry and the
    networking page say so.
    """
    from vibe.cardano.node.__main__ import topology_peers

    data = CASES[name]["traces"][-1]["data"]
    firewalled = [
        (ap["address"], ap["port"])
        for _, _, group in data["localRoots"]
        for ap, cfg in group
        if cfg["behindFirewall"] and "port" in ap
    ]
    assert firewalled, "the recorded case has no behindFirewall root"
    result, _, _ = _run_vibe(name, tmp_path, monkeypatch)
    assert not isinstance(result, str), result
    dialled = {(p.host, p.port) for p in topology_peers(result)}
    # ``::ffff:192.0.2.1`` equals ``192.0.2.1`` under ``Eq IP``; it is dialled
    # once, under whichever spelling came first.
    for host, port in firewalled:
        ip = ipaddress.ip_address(host)
        alt = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
        spellings = {host} | ({str(alt)} if alt else set())
        assert any((s, port) in dialled for s in spellings), (host, port)
    for doc in ("docs/specs/gaps/networking.md", "docs/development/subsystems/networking.md"):
        text = " ".join((ROOT / doc).read_text().split())
        assert _BEHIND_FIREWALL_RECORD in text, doc
        assert "Core.hs:1390-1397" in text, doc


def test_devnet_node3_dials_both_haskell_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The devnet's vibe-node (pool 3) topology, as init_env.rewrite_topologies
    writes it: 11.2.4 reads two local roots, so vibe dials exactly those two.
    """
    from vibe.cardano.node.__main__ import topology_peers

    result, _, _ = _run_vibe("devnet-node3", tmp_path, monkeypatch)
    assert not isinstance(result, str)
    assert [(p.host, p.port) for p in topology_peers(result)] == [
        ("haskell-node-1", 3001),
        ("haskell-node-2", 3001),
    ]


def _main_argv(tmp_path: Path, topology: Path | str) -> list[str]:
    return [
        "run",
        "--config",
        str(DEVNET_ENV / "configuration.yaml"),
        "--database-path",
        str(tmp_path / "db"),
        "--socket-path",
        str(tmp_path / "node.socket"),
        "--topology",
        str(topology),
    ]


class _Records(list[Any]):
    """Collects the records of the ``vibe.cardano.node`` logger (``configure_logging``
    replaces the root handlers, so caplog's would be dropped).
    """


@pytest.fixture
def startup(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[list[Any], _Records]]:
    import logging

    import vibe.cardano.node.run as run_module

    if not (DEVNET_ENV / "configuration.yaml").exists():
        pytest.skip("devnet vectors not present")
    calls: list[Any] = []
    monkeypatch.setattr(run_module, "run_node", calls.append)
    monkeypatch.delenv("VIBE_MITHRIL_SNAPSHOT_PATH", raising=False)
    records = _Records()
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    log = logging.getLogger("vibe.cardano.node")
    log.addHandler(handler)
    yield calls, records
    log.removeHandler(handler)


@pytest.mark.parametrize("name", _PRAOS_ACCEPTED)
def test_main_dials_the_recorded_roots(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    startup: tuple[list[Any], _Records],
) -> None:
    """``main`` reads ``--topology`` as runNode does (Run.hs:366-376): the node
    starts, traces what 11.2.4 traced (``NetworkConfigUpdate*`` from
    readTopologyFile, then ``NetworkConfig``), dials the recorded roots and keeps
    the topology on its ``NodeConfig``.
    """
    from vibe.cardano.node import __main__ as entry

    calls, records = startup
    case = oracle.CASES[name]
    case_dir = tmp_path / name
    case_dir.mkdir()
    arg = oracle.write_case(case, case_dir)
    if case.relative:
        monkeypatch.chdir(case_dir)
    assert entry.main(_main_argv(tmp_path, arg)) == 0
    (config,) = calls
    assert [(p.host, p.port) for p in config.peers] == _expected_peers(name, case.mode)
    assert isinstance(config.topology, t.NetworkTopology)
    traced = [r.startup_trace for r in records if hasattr(r, "startup_trace")]
    for tr in traced:
        if tr.get("peerSnapshotFile"):
            tr["peerSnapshotFile"] = tr["peerSnapshotFile"].replace(str(case_dir), "<cfg>")
    assert traced == [tr["data"] for tr in CASES[name]["traces"]]


@pytest.mark.parametrize("name", _REFUSED)
def test_main_refuses_the_recorded_refusals(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    startup: tuple[list[Any], _Records],
) -> None:
    """A topology 11.2.4 refused stops ``main`` with exit status 1 and
    readTopologyFileOrError's line (TopologyP2P.hs:145-150, Haskell's ``error``
    after the program name), ``cardano-node: `` read as ``vibe-node: ``. GHC's
    CallStack lines are not compared. The database is never touched: Run.hs:370
    reads the topology before Node.run opens it (:496).
    """
    from vibe.cardano.node import __main__ as entry

    calls, _ = startup
    case = oracle.CASES[name]
    case_dir = tmp_path / name
    case_dir.mkdir()
    arg = oracle.write_case(case, case_dir)
    if case.relative:
        monkeypatch.chdir(case_dir)
    assert entry.main(_main_argv(tmp_path, arg)) == 1
    assert calls == []
    assert not (tmp_path / "db").exists()
    err = capsys.readouterr().err.replace(str(case_dir), "<cfg>")
    ours = err.splitlines()[0]
    want = CASES[name]["lines"][0].replace("cardano-node: ", "vibe-node: ", 1)
    assert ours == want


def test_srv_access_points_are_skipped_not_refused(
    tmp_path: Path, startup: tuple[list[Any], _Records]
) -> None:
    """A port-less access point is an SRV domain that 11.2.4 accepts
    (RelayAccessPoint.hs:69-73; the ``ports`` golden). vibe has no SRV lookup,
    so it warns and dials the rest.
    """
    from vibe.cardano.node import __main__ as entry

    calls, records = startup
    topo = _write(tmp_path, {"localRoots": [{"accessPoints": [
        {"address": "_cardano._tcp.example.org"}, {"address": "192.0.2.7", "port": 3001}],
        "advertise": False, "valency": 2}], "publicRoots": []})  # fmt: skip
    assert entry.main(_main_argv(tmp_path, topo)) == 0
    (config,) = calls
    assert [(p.host, p.port) for p in config.peers] == [("192.0.2.7", 3001)]
    assert any(
        r.levelname == "WARNING" and "_cardano._tcp.example.org." in r.getMessage()
        for r in records
    )


@pytest.mark.parametrize(
    ("peer_sharing", "producer", "warned"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_peer_sharing_block_producer_warning(
    tmp_path: Path, peer_sharing: bool, producer: bool, warned: bool
) -> None:
    """Run.hs:377-382: ``PeerSharingEnabled`` on a node with a protocol file
    traces this ``NetworkConfigUpdateWarning`` (severity Warning,
    Tracers/Startup.hs:398) after ``NetworkConfig``; nothing otherwise.
    """
    import logging

    from vibe.cardano.node import __main__ as entry

    nc = dataclasses.replace(
        _nc(_write(tmp_path, {"localRoots": [], "publicRoots": []}), ConsensusMode.PRAOS_MODE,
            producer=producer),
        peer_sharing=peer_sharing,
    )  # fmt: skip
    records: list[Any] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    log = logging.getLogger("vibe.cardano.node")
    log.addHandler(handler)
    old = log.level
    log.setLevel(logging.INFO)
    try:
        entry.read_network_topology(nc)
    finally:
        log.removeHandler(handler)
        log.setLevel(old)
    traced = [r.startup_trace for r in records if hasattr(r, "startup_trace")]
    warning = {
        "kind": "NetworkConfigUpdateWarning",
        "message": "Mainnet block producers may not meet the Praos performance guarantees "
        "and host IP address will be leaked since peer sharing is enabled.",
    }
    assert [tr["kind"] for tr in traced][-1] == (
        "NetworkConfigUpdateWarning" if warned else "NetworkConfig"
    )
    assert (warning in traced) is warned
    if warned:
        assert [r.levelname for r in records if hasattr(r, "startup_trace")][-1] == "WARNING"


def test_read_topology_file_or_error_prefix(tmp_path: Path) -> None:
    """The ``readTopologyFileOrError`` prefix (TopologyP2P.hs:145-150): a ``Left`` becomes an
    ``error`` with the ``...TopologyP2P.readTopologyFile: `` prefix; a ``Right``
    is the topology itself.
    """
    missing = str(tmp_path / "missing.json")
    with pytest.raises(t.TopologyFileError) as exc:
        t.read_topology_file_or_error(_nc(missing, ConsensusMode.PRAOS_MODE))
    assert str(exc.value) == (
        "Cardano.Node.Configuration.TopologyP2P.readTopologyFile: "
        "Cardano.Node.Configuration.Topology.readTopologyFile: "
        f"{missing}: withBinaryFile: does not exist (No such file or directory)"
    )
    ok = _write(tmp_path, {"localRoots": [], "publicRoots": []})
    nt = t.read_topology_file_or_error(_nc(ok, ConsensusMode.PRAOS_MODE))
    assert isinstance(nt, t.NetworkTopology)
