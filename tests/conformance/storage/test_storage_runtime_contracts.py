"""The M7.2.0 storage and runtime contracts match the Haskell 11.2.4 sources.

Each check reads the Haskell definition from the vendored sources (or, for
fs-api, which is not vendored, from the frozen excerpt in ``golden/``) and
compares it with the Python contract:

* record fields: the Python Protocol methods / dataclass fields are the
  Haskell record fields in the same order, snake-cased, with the record
  prefix dropped (``tipSlotNo`` -> ``slot_no``, ``getTip_`` -> ``get_tip``);
* sum types: every Haskell constructor has its Python class or enum member,
  and there are no extra ones;
* constants: file names, timeouts and defaults equal the Haskell literals;
* fakes: each fake has exactly the methods of the record it fakes.

A new field or constructor in a future Haskell pin fails here until the
contract follows it. Behaviour is verified by the implementing modules.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from pathlib import Path
from types import ModuleType

import pytest

from vibe.cardano.node import configuration, db_lock, db_marker, recovery, topology
from vibe.cardano.node.protocol import shelley
from vibe.cardano.storage.fs import api as fs_api
from vibe.cardano.storage.immutable_db import api as imm
from vibe.cardano.storage.volatile_db import api as vol
from vibe.cardano.testing.fakes import fs as fake_fs
from vibe.cardano.testing.fakes import storage as fake_storage

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[3]
CONSENSUS = ROOT / "vendor/ouroboros-consensus"
STORAGE = CONSENSUS / "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage"
DIFFUSION = (
    CONSENSUS
    / "ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus"
)
NODE = ROOT / "vendor/cardano-node/cardano-node/src/Cardano/Node"
NETWORK = ROOT / "vendor/ouroboros-network"
FS_API_GOLDEN = Path(__file__).parent / "golden/fs-api-0.4.0.0-System-FS-API.hs"


# ---------------------------------------------------------------------------
# A small reader for Haskell data declarations
# ---------------------------------------------------------------------------


def _src(path: Path) -> str:
    text = path.read_text()
    return re.sub(r"--.*", "", text)  # line comments (incl. haddock) out


def _decl(src: str, name: str) -> str:
    """The text of ``data|newtype name ...`` up to the next top-level line."""
    m = re.search(rf"^(?:data|newtype) {name}\b.*$", src, re.M)
    assert m, f"no declaration of {name}"
    rest = src[m.end() :].split("\n")
    body = [m.group(0)]
    for line in rest:
        if line and not line[0].isspace():
            break
        body.append(line)
    return "\n".join(body)


def record_fields(src: str, name: str) -> list[str]:
    decl = _decl(src, name)
    inner = decl[decl.index("{") + 1 : decl.rindex("}")]
    return re.findall(r"(?:^|[{,])\s*([a-z][A-Za-z0-9_']*)\s*::", inner, re.M)


def constructors(src: str, name: str) -> list[str]:
    decl = _decl(src, name)
    if re.search(rf"^data {name}\b[^=]*\bwhere\s*$", decl, re.M):  # GADT
        return re.findall(r"^\s+([A-Z]\w*)\s*::", decl, re.M)
    body = decl.split("=", 1)[1]
    body = re.split(r"^\s*deriving\b", body, flags=re.M)[0]
    alternatives, depth, cur = [], 0, ""
    for ch in body:
        depth += ch in "({[" and 1 or ch in ")}]" and -1 or 0
        if ch == "|" and depth == 0:
            alternatives.append(cur)
            cur = ""
        else:
            cur += ch
    alternatives.append(cur)
    return [re.search(r"[A-Z]\w*", a).group(0) for a in alternatives]


def snake(name: str, prefix: str = "") -> str:
    name = name.removeprefix(prefix).rstrip("_").replace("IPv", "Ipv")
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def protocol_methods(cls: type) -> list[str]:
    return [n for n, v in vars(cls).items() if not n.startswith("_") and callable(v)]


def public_methods(cls: type) -> set[str]:
    return {n for n, v in vars(cls).items() if not n.startswith("_") and callable(v)}


def dataclass_fields(cls: type) -> list[str]:
    return [f.name for f in dataclasses.fields(cls)]


class Mismatches(list[str]):
    def record(self, label: str, haskell: list[str], ours: list[str]) -> None:
        if haskell != ours:
            self.append(f"{label}: Haskell {haskell} vs ours {ours}")

    def sum_type(
        self, label: str, haskell: list[str], module: ModuleType, base: type | None = None
    ) -> None:
        for con in haskell:
            cls = getattr(module, con, None)
            if cls is None:
                self.append(f"{label}: no class for constructor {con}")
            elif base is not None and not (isinstance(cls, type) and issubclass(cls, base)):
                self.append(f"{label}: {con} is not a {base.__name__}")
        if base is not None:
            extra = {
                c.__name__
                for c in vars(module).values()
                if isinstance(c, type) and issubclass(c, base) and c is not base
            } - set(haskell)
            if extra:
                self.append(f"{label}: constructors not in Haskell: {sorted(extra)}")

    def enum(self, label: str, haskell: list[str], ours: type[enum.Enum]) -> None:
        self.record(label, haskell, [m.value for m in ours])


def test_reader_sees_haskell_shapes() -> None:
    """Guard the reader itself on a record, a sum type and a GADT."""
    src = _src(STORAGE / "VolatileDB/API.hs")
    assert record_fields(src, "BlockInfo")[:2] == ["biHash", "biSlotNo"]
    assert constructors(_src(STORAGE / "ImmutableDB/API.hs"), "SeekBlockError") == [
        "TargetNewerThanTip",
        "TipIsOrigin",
    ]
    assert constructors(_src(STORAGE / "Common.hs"), "BlockComponent")[-1] == "GetApply"


# ---------------------------------------------------------------------------
# Storage contracts
# ---------------------------------------------------------------------------


def test_immutable_db_api_matches_haskell() -> None:
    src = _src(STORAGE / "ImmutableDB/API.hs")
    common = _src(STORAGE / "Common.hs")
    bad = Mismatches()
    record = [snake(f) for f in record_fields(src, "ImmutableDB")]
    bad.record("ImmutableDB", record, protocol_methods(imm.ImmutableDB))
    bad.record(
        "Iterator",
        [snake(f, "iterator") for f in record_fields(src, "Iterator")],
        protocol_methods(imm.Iterator),
    )
    bad.record(
        "Tip", [snake(f, "tip") for f in record_fields(src, "Tip")], dataclass_fields(imm.Tip)
    )
    bad.enum("SeekBlockError", constructors(src, "SeekBlockError"), imm.SeekBlockError)
    bad.sum_type("MissingBlock", constructors(src, "MissingBlock"), imm)
    bad.sum_type("ApiMisuse", constructors(src, "ApiMisuse"), imm, imm.ApiMisuse)
    bad.sum_type(
        "UnexpectedFailure", constructors(src, "UnexpectedFailure"), imm, imm.UnexpectedFailure
    )
    bad.sum_type("IteratorResult", constructors(src, "IteratorResult"), imm)
    gadt = constructors(common, "BlockComponent")
    bad.enum(
        "BlockComponent", [c for c in gadt if c not in ("GetPure", "GetApply")], imm.BlockComponent
    )
    bad.sum_type("BlockComponent", ["GetPure", "GetApply"], imm)
    bad.sum_type("StreamFrom", constructors(common, "StreamFrom"), imm)
    bad.sum_type("StreamTo", constructors(common, "StreamTo"), imm)
    bad.record(
        "FakeImmutableDB",
        sorted(record),
        sorted(public_methods(fake_storage.FakeImmutableDB)),
    )
    assert not bad, "\n".join(bad)


def test_volatile_db_api_matches_haskell() -> None:
    src = _src(STORAGE / "VolatileDB/API.hs")
    bad = Mismatches()
    record = [snake(f) for f in record_fields(src, "VolatileDB")]
    bad.record("VolatileDB", record, protocol_methods(vol.VolatileDB))
    bad.record(
        "BlockInfo",
        [snake(f, "bi") for f in record_fields(src, "BlockInfo")],
        dataclass_fields(vol.BlockInfo),
    )
    bad.sum_type("ApiMisuse", constructors(src, "ApiMisuse"), vol, vol.ApiMisuse)
    bad.sum_type(
        "UnexpectedFailure", constructors(src, "UnexpectedFailure"), vol, vol.UnexpectedFailure
    )
    bad.record(
        "FakeVolatileDB", sorted(record), sorted(public_methods(fake_storage.FakeVolatileDB))
    )
    assert not bad, "\n".join(bad)


def test_fs_api_matches_frozen_fs_api() -> None:
    src = _src(FS_API_GOLDEN)
    bad = Mismatches()
    record = [snake(f) for f in record_fields(src, "HasFS")]
    bad.record("HasFS", record, protocol_methods(fs_api.HasFS))
    bad.record("SimHasFS", sorted(record), sorted(public_methods(fake_fs.SimHasFS)))
    bad.sum_type("OpenMode", constructors(src, "OpenMode"), fs_api)
    bad.enum("AllowExisting", constructors(src, "AllowExisting"), fs_api.AllowExisting)
    bad.enum("FsErrorType", constructors(src, "FsErrorType"), fs_api.FsErrorType)
    assert not bad, "\n".join(bad)


# ---------------------------------------------------------------------------
# Node contracts
# ---------------------------------------------------------------------------


def test_node_configuration_matches_haskell() -> None:
    pom = _src(NODE / "Configuration/POM.hs")
    types = _src(NODE / "Types.hs")
    bad = Mismatches()
    for name, src, prefix, cls in [
        ("NodeConfiguration", pom, "nc", configuration.NodeConfiguration),
        ("SocketConfig", _src(NODE / "Configuration/Socket.hs"), "nc", configuration.SocketConfig),
        ("ProtocolFilepaths", types, "", configuration.ProtocolFilepaths),
        (
            "NodeByronProtocolConfiguration",
            types,
            "npcByron",
            configuration.NodeByronProtocolConfiguration,
        ),
        (
            "NodeShelleyProtocolConfiguration",
            types,
            "npcShelley",
            configuration.NodeShelleyProtocolConfiguration,
        ),
        (
            "NodeAlonzoProtocolConfiguration",
            types,
            "npcAlonzo",
            configuration.NodeAlonzoProtocolConfiguration,
        ),
        (
            "NodeConwayProtocolConfiguration",
            types,
            "npcConway",
            configuration.NodeConwayProtocolConfiguration,
        ),
        (
            "NodeDijkstraProtocolConfiguration",
            types,
            "npcDijkstra",
            configuration.NodeDijkstraProtocolConfiguration,
        ),
        (
            "NodeHardForkProtocolConfiguration",
            types,
            "npc",
            configuration.NodeHardForkProtocolConfiguration,
        ),
        ("NodeCheckpointsConfiguration", types, "npc", configuration.NodeCheckpointsConfiguration),
        (
            "ShutdownConfig",
            _src(NODE / "Handlers/Shutdown.hs"),
            "sc",
            configuration.ShutdownConfig,
        ),
        (
            "AcceptedConnectionsLimit",
            _src(
                NETWORK
                / "ouroboros-network/framework/lib/Ouroboros/Network/Server/RateLimiting.hs"
            ),
            "acceptedConnections",
            configuration.AcceptedConnectionsLimit,
        ),
    ]:
        bad.record(
            name, [snake(f, prefix) for f in record_fields(src, name)], dataclass_fields(cls)
        )
    bad.sum_type("KESSource", constructors(types, "KESSource"), configuration)
    bad.sum_type(
        "NodeDatabasePaths",
        constructors(_src(DIFFUSION / "Node.hs"), "NodeDatabasePaths"),
        configuration,
    )
    bad.sum_type(
        "ShutdownOn",
        constructors(_src(NODE / "Handlers/Shutdown.hs"), "ShutdownOn"),
        configuration,
    )
    bad.sum_type(
        "LedgerDbSelectorFlag",
        constructors(_src(NODE / "Configuration/LedgerDB.hs"), "LedgerDbSelectorFlag"),
        configuration,
    )
    bad.enum(
        "ResponderCoreAffinityPolicy",
        constructors(pom, "ResponderCoreAffinityPolicy"),
        configuration.ResponderCoreAffinityPolicy,
    )
    bad.enum(
        "DiffusionMode",
        constructors(
            _src(NETWORK / "ouroboros-network/api/lib/Ouroboros/Network/DiffusionMode.hs"),
            "DiffusionMode",
        ),
        configuration.DiffusionMode,
    )
    bad.enum(
        "ConsensusMode",
        constructors(
            _src(NETWORK / "cardano-diffusion/api/lib/Cardano/Network/ConsensusMode.hs"),
            "ConsensusMode",
        ),
        configuration.ConsensusMode,
    )
    # POM.hs:943-947: all unset resolves to (1, 1.5, 5); a partial set is an error.
    m = re.search(r"\(Nothing, Nothing, Nothing\) -> pure \(([\d.]+), ([\d.]+), ([\d.]+)\)", pom)
    assert m, "makeNodeConfiguration no longer defaults the mempool timeouts"
    if tuple(float(x) for x in m.groups()) != configuration.MEMPOOL_TIMEOUTS_DEFAULT:
        bad.append(f"MEMPOOL_TIMEOUTS_DEFAULT: Haskell {m.groups()}")
    assert not bad, "\n".join(bad)


def test_topology_matches_haskell() -> None:
    topo = _src(NETWORK / "ouroboros-network/lib/Ouroboros/Network/Diffusion/Topology.hs")
    api = NETWORK / "ouroboros-network/api/lib/Ouroboros/Network/PeerSelection"
    cardano = NETWORK / "cardano-diffusion/api/lib/Cardano/Network/PeerSelection"
    bad = Mismatches()
    for name in (
        "NetworkTopology",
        "LocalRootPeersGroups",
        "LocalRootPeersGroup",
        "PublicRootPeers",
        "LocalRoots",
        "RootConfig",
    ):
        bad.record(
            name,
            [snake(f) for f in record_fields(topo, name)],
            dataclass_fields(getattr(topology, name)),
        )
    bad.record(
        "LocalRootConfig",
        [
            snake(f)
            for f in record_fields(
                _src(
                    NETWORK / "ouroboros-network/lib/Ouroboros/Network/PeerSelection/State"
                    "/LocalRootPeers.hs"
                ),
                "LocalRootConfig",
            )
        ],
        dataclass_fields(topology.LocalRootConfig),
    )
    bad.sum_type(
        "RelayAccessPoint",
        constructors(_src(api / "RelayAccessPoint.hs"), "RelayAccessPoint"),
        topology,
    )
    bad.enum(
        "PeerAdvertise",
        constructors(_src(api / "PeerAdvertise.hs"), "PeerAdvertise"),
        topology.PeerAdvertise,
    )
    ledger_peers = _src(api / "LedgerPeers/Type.hs")
    bad.sum_type("UseLedgerPeers", constructors(ledger_peers, "UseLedgerPeers"), topology)
    bad.sum_type("AfterSlot", constructors(ledger_peers, "AfterSlot"), topology)
    bad.sum_type(
        "UseBootstrapPeers",
        constructors(_src(cardano / "Bootstrap.hs"), "UseBootstrapPeers"),
        topology,
    )
    bad.enum(
        "PeerTrustable",
        constructors(_src(cardano / "PeerTrustable.hs"), "PeerTrustable"),
        topology.PeerTrustable,
    )
    bad.enum(
        "Provenance",
        constructors(
            _src(
                NETWORK
                / "ouroboros-network/framework/lib/Ouroboros/Network/ConnectionManager/Types.hs"
            ),
            "Provenance",
        ),
        topology.Provenance,
    )
    assert not bad, "\n".join(bad)


def test_leader_credentials_contract_matches_haskell() -> None:
    src = _src(NODE / "Protocol/Shelley.hs")
    common = _src(
        CONSENSUS
        / "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs"
    )
    bad = Mismatches()
    bad.record(
        "ShelleyLeaderCredentials",
        [
            snake(f, "shelleyLeaderCredentials")
            for f in record_fields(common, "ShelleyLeaderCredentials")
        ],
        dataclass_fields(shelley.ShelleyLeaderCredentials),
    )
    bad.sum_type(
        "PraosLeaderCredentialsError",
        constructors(src, "PraosLeaderCredentialsError"),
        shelley,
        shelley.PraosLeaderCredentialsError,
    )
    bad.sum_type(
        "GenesisReadError",
        constructors(src, "GenesisReadError"),
        shelley,
        shelley.GenesisReadError,
    )
    assert not bad, "\n".join(bad)


def test_db_lock_marker_and_clean_shutdown_match_haskell() -> None:
    lock = _src(DIFFUSION / "Node/DbLock.hs")
    marker = _src(DIFFUSION / "Node/DbMarker.hs")
    rec = _src(DIFFUSION / "Node/Recovery.hs")
    bad = Mismatches()

    def literal(src: str, pattern: str) -> str:
        m = re.search(pattern, src)
        assert m, pattern
        return m.group(1)

    if db_lock.DB_LOCK_FS_PATH != fs_api.FsPath(
        (literal(lock, r'dbLockFsPath = fsPathFromList \["(\w+)"\]'),)
    ):
        bad.append("DB_LOCK_FS_PATH")
    if db_lock.DB_LOCK_TIMEOUT != float(
        literal(lock, r"dbLockTimeout = Time\.secondsToDiffTime (\d+)")
    ):
        bad.append("DB_LOCK_TIMEOUT")
    if db_marker.DB_MARKER_FILE != literal(marker, r'dbMarkerFile = "(\w+)"'):
        bad.append("DB_MARKER_FILE")
    if recovery.CLEAN_SHUTDOWN_MARKER_FILE != fs_api.FsPath(
        (literal(rec, r'cleanShutdownMarkerFile = mkFsPath \["(\w+)"\]'),)
    ):
        bad.append("CLEAN_SHUTDOWN_MARKER_FILE")
    bad.sum_type(
        "DbMarkerError", constructors(marker, "DbMarkerError"), db_marker, db_marker.DbMarkerError
    )
    bad.sum_type("DbLocked", constructors(lock, "DbLocked"), db_lock)
    assert not bad, "\n".join(bad)
