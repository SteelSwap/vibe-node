"""The cutover gates of the node-to-node diffusion wiring (M7.7.12c, VNODE-567).

The cutover replaced the legacy ``PeerManager`` (one chain-sync peer, a shared
range queue, a block processor fed from the connection) with the ported
per-connection apps of Haskell's ``mkApps``
(``Ouroboros/Consensus/Network/NodeToNode.hs:759-793``): a chain-sync client, a
block-fetch client and a keep-alive client per hot peer, run by
``InitiatorConnection`` under the kernel's ``NodeKernel.blockFetchLogic``
decision thread (``initNodeKernel``, ``Ouroboros/Consensus/NodeKernel.hs:229-240``).
An invalid block punishes the fetching thread only (``mkPunishThisThread``,
``InvalidBlockPunishment.hs:49-53``), and the block-fetch initiator keeps
Haskell's ingress budget (``blockFetchProtocolLimits``,
``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:383-405``).

Each gate (``test_gate_*``) asserts one structural fact of that wiring by AST,
so it never imports the node. The legacy names are listed below, so a use that
comes back fails its gate. The module and attribute scan is the ChainDB
cutover's scanner (``tests/storage/chain_db/test_c2_cutover_manifest.py``),
loaded by path, with the same rules: every AST node counts, relative imports
are resolved, a non-docstring string constant equal to a legacy name counts.
The legacy client and server classes are judged by definition and import
instead, because their names are also Haskell's mini-protocol labels
(``"ChainSyncClient"``, ``"BlockFetchClient"`` in ``node/n2n_connection.py``).

This is a floor, not proof: dynamically built names escape it. The cutover's
behavioural tests (the two-node loopback, the kernel and connector tests, the
devnet battery) remain the acceptance.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
SRC_PACKAGES = ("vibe-cardano", "vibe-core", "vibe-tools")


def _load_c2_scanner() -> Any:
    path = Path(__file__).resolve().parents[1] / "storage/chain_db/test_c2_cutover_manifest.py"
    spec = importlib.util.spec_from_file_location("vibe_tests_c2_cutover_scanner", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


C2 = _load_c2_scanner()

#: The legacy outbound path's module (deleted at the cutover). Haskell: the
#: per-connection apps run by the peer state actions (``withPeerStateActions``,
#: ``PeerStateActions.hs:592-620``); vibe: ``node/static_peers.py`` dials and
#: ``node/n2n_connection.py`` runs them.
LEGACY_MODULES = frozenset({"vibe.cardano.node.peer_manager"})

#: Distinctive names only the legacy ``PeerManager`` used.
LEGACY_ATTRIBUTES = frozenset(
    {
        "_RangeTracker",  # the shared range queue; the fetch decision owns in-flight state
        "_fetch_ranges",  # ranges come from the FetchRequest's fragments
        "_run_range_builder",
        "_shared_block_processor",  # blocks go to ChainSel by addBlockAsync from the fetch client
        "_inline_block_processor",
        "_process_block_inline",
        "_nonce_worker",
        "peer_tip_block_no_tvar",  # forge gate 1 reads CandidatePeerTip
        "_chain_sync_peer",  # every hot peer runs chain-sync, not the first one only
    }
)

#: The legacy client and server halves of the chain-sync and block-fetch
#: modules. No product module may define them, and nothing may import them.
LEGACY_DEFINITIONS: dict[str, frozenset[str]] = {
    "vibe.cardano.network.chainsync_protocol": frozenset(
        {
            "ChainSyncClient",
            "OnRollForward",
            "OnRollBackward",
            "run_chain_sync",
            "ChainProvider",
            "_send_update",
            "run_chain_sync_server",
        }
    ),
    "vibe.cardano.network.blockfetch_protocol": frozenset(
        {
            "BlockFetchClient",
            "OnBlockReceived",
            "OnNoBlocks",
            "run_block_fetch_pipelined",
            "BlockProvider",
            "run_block_fetch_server",
        }
    ),
}

#: Names no product module defines anywhere (the M7 server keeps its own
#: ``blockfetch_server.run_block_fetch_server``, so that one is judged per module).
NOWHERE_DEFINED = frozenset(
    {
        "ChainSyncClient",
        "run_chain_sync",
        "ChainProvider",
        "BlockFetchClient",
        "run_block_fetch_pipelined",
        "BlockProvider",
    }
)

#: The environment switch of the legacy sync path; nothing reads it.
LEGACY_ENV = "VIBE_STRICT_SYNC"

#: What the node's run wires in at the cutover (``node/run.py``).
RUN_WIRING = frozenset(
    {
        "init_cardano_block_fetch_kernel",
        "start_block_fetch_logic",
        "mk_initiator_apps",
        "StaticPeerConnector",
        "static_peers",
        "CandidatePeerTip",
        "register_block_decoders",
        # M7.7.11b: aTxSubmission2Client's reader over the node's mempool
        "node_tx_submission_reader",
    }
)


# ---------------------------------------------------------------------------
# Scanners
# ---------------------------------------------------------------------------


def _src_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for pkg in SRC_PACKAGES:
        src = root / "packages" / pkg / "src"
        if src.is_dir():
            out += [
                p
                for p in sorted(src.rglob("*.py"))
                if not C2.SKIP_DIRS.intersection(p.relative_to(src).parts[:-1])
            ]
    return out


def _module_name(root: Path, path: Path) -> str:
    for pkg in SRC_PACKAGES:
        src = root / "packages" / pkg / "src"
        if path.is_relative_to(src):
            parts = list(path.relative_to(src).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            return ".".join(parts)
    return path.relative_to(root).as_posix()


def _all_entries(tree: ast.Module) -> set[str]:
    out: set[str] = set()
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
            and isinstance(node.value, (ast.List, ast.Tuple))
        ):
            out.update(
                e.value
                for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    return out


def legacy_definitions(root: Path) -> list[str]:
    """Definitions, ``__all__`` entries and imports of the legacy client and server halves."""
    found: list[str] = []
    for path in _src_files(root):
        user = _module_name(root, path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        own = LEGACY_DEFINITIONS.get(user, frozenset())
        banned = own | NOWHERE_DEFINED
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name in banned:
                    found.append(f"{user}: defines {node.name}")
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id in banned:
                        found.append(f"{user}: defines {t.id}")
        found += [f"{user}: __all__ lists {n}" for n in sorted(_all_entries(tree) & own)]
        package = user if path.name == "__init__.py" else user.rpartition(".")[0]
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            src = C2.Source(user, path, package)
            base = C2._resolve_from(src, node.module, node.level)
            names = LEGACY_DEFINITIONS.get(base or "", frozenset())
            found += [f"{user}: imports {base}.{a.name}" for a in node.names if a.name in names]
    return sorted(set(found))


def _is_unlimited(value: ast.expr) -> bool:
    """Whether ``value`` is an int literal the mux reads as unlimited (``limit <= 0``).

    A signed literal (``-1``, ``+0``) parses as a ``UnaryOp``, not a
    ``Constant``, so the literal is evaluated rather than matched.
    """
    try:
        literal = ast.literal_eval(value)
    except ValueError, TypeError, SyntaxError, MemoryError, RecursionError:
        return False
    return isinstance(literal, int) and not isinstance(literal, bool) and literal <= 0


def ingress_overrides(root: Path) -> list[str]:
    """Assignments and keyword arguments that set ``max_ingress_size`` to unlimited.

    A parameter default of 0 (the mux's own ``add_protocol`` convention, kept) is
    not an override.
    """
    found: list[str] = []
    for path in _src_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(root).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    name = t.attr if isinstance(t, ast.Attribute) else getattr(t, "id", None)
                    if (
                        name == "max_ingress_size"
                        and node.value is not None
                        and _is_unlimited(node.value)
                    ):
                        found.append(f"{rel}:{node.lineno}")
            elif (
                isinstance(node, ast.keyword)
                and node.arg == "max_ingress_size"
                and _is_unlimited(node.value)
            ):
                found.append(f"{rel}:{node.value.lineno}")
    # ast.walk is breadth-first: put the sites back in file and line order
    return sorted(found, key=lambda s: (s.rpartition(":")[0], int(s.rpartition(":")[2])))


def env_mentions(root: Path, needle: str = LEGACY_ENV) -> list[str]:
    """Product files (``src`` and every text file under ``infra/``) that mention ``needle``."""
    paths = _src_files(root)
    infra = root / "infra"
    if infra.is_dir():
        paths += [p for p in sorted(infra.rglob("*")) if p.is_file()]
    found: list[str] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError, OSError:
            continue
        if needle in text:
            found.append(path.relative_to(root).as_posix())
    return found


def referenced_names(path: Path) -> set[str]:
    """Every ``Name``, ``Attribute`` and imported name in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            out.update(a.asname or a.name for a in node.names)
    return out


def _legacy() -> Any:
    return C2.Legacy(modules=LEGACY_MODULES, attributes=LEGACY_ATTRIBUTES, file_names=frozenset())


def _remaining_uses(root: Path) -> list[str]:
    uses, errors = C2.scan(root, _legacy())
    out = errors + [f"{u.user}: {u.kind} {u.value}" for u in sorted(uses)]
    out += [f"{m} still exists" for m in sorted(LEGACY_MODULES) if _module_path(root, m)]
    return out


def _module_path(root: Path, dotted: str) -> Path | None:
    rel = Path(*dotted.split("."))
    for pkg in SRC_PACKAGES:
        src = root / "packages" / pkg / "src"
        for cand in (src / rel.with_suffix(".py"), src / rel / "__init__.py"):
            if cand.is_file():
                return cand
    return None


# ---------------------------------------------------------------------------
# Scanner self-tests
# ---------------------------------------------------------------------------

VC = "packages/vibe-cardano/src/vibe/cardano"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _tree(root: Path) -> None:
    for pkg in ("", "/network", "/node"):
        _write(root, f"{VC}{pkg}/__init__.py", "")


def test_definition_scan_sees_definitions_exports_and_imports(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/network/chainsync_protocol.py",
        "__all__ = ['ChainSyncState', 'run_chain_sync_server']\n"
        "class ChainSyncState: ...\n"
        "async def run_chain_sync_server(): ...\n",
    )
    _write(
        tmp_path,
        f"{VC}/network/blockfetch_server.py",
        "async def run_block_fetch_server(): ...\n",
    )
    _write(
        tmp_path,
        f"{VC}/node/x.py",
        "def f():\n    from ..network.blockfetch_protocol import run_block_fetch_pipelined\n"
        "LABEL = 'ChainSyncClient'\n",
    )
    assert legacy_definitions(tmp_path) == [
        "vibe.cardano.network.chainsync_protocol: __all__ lists run_chain_sync_server",
        "vibe.cardano.network.chainsync_protocol: defines run_chain_sync_server",
        "vibe.cardano.node.x: imports "
        "vibe.cardano.network.blockfetch_protocol.run_block_fetch_pipelined",
    ]


def test_ingress_scan_sees_assignments_and_keywords_not_defaults(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/node/x.py",
        "def add(max_ingress_size: int = 0): ...\n"
        "def f(ch, mux):\n"
        "    ch.max_ingress_size = 0\n"
        "    mux.add_protocol(2, max_ingress_size=0)\n"
        "    ch.max_ingress_size = 23_083_962\n"
        "    ch.max_ingress_size = -1\n"
        "    mux.add_protocol(3, max_ingress_size=-1)\n"
        "    ch.max_ingress_size = +0\n"
        "    ch.max_ingress_size = -(-5)\n",
    )
    rel = f"{VC}/node/x.py"
    assert ingress_overrides(tmp_path) == [
        f"{rel}:3",
        f"{rel}:4",
        f"{rel}:6",
        f"{rel}:7",
        f"{rel}:8",
    ]


def test_env_scan_reads_infra_text_files(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(tmp_path, "infra/deploy/compose.yml", f"environment:\n  {LEGACY_ENV}: 'true'\n")
    _write(tmp_path, "infra/deploy/blob.bin", "")
    (tmp_path / "infra/deploy/blob.bin").write_bytes(b"\xff\xfe\x00")
    assert env_mentions(tmp_path) == ["infra/deploy/compose.yml"]


def test_module_scan_sees_a_lazy_peer_manager_import(tmp_path: Path) -> None:
    _tree(tmp_path)
    _write(
        tmp_path,
        f"{VC}/node/run.py",
        "def g(m):\n"
        "    from vibe.cardano.node.peer_manager import PeerManager\n"
        "    return m.peer_tip_block_no_tvar\n",
    )
    assert _remaining_uses(tmp_path) == [
        "vibe.cardano.node.run: attribute peer_tip_block_no_tvar",
        "vibe.cardano.node.run: module vibe.cardano.node.peer_manager",
    ]


# ---------------------------------------------------------------------------
# The cutover gates
# ---------------------------------------------------------------------------


def test_gate_no_peer_manager() -> None:
    """The legacy ``PeerManager`` and its shared fetch path are gone.

    Haskell runs every hot peer's chain-sync, block-fetch and keep-alive client
    (``mkApps``, ``Ouroboros/Consensus/Network/NodeToNode.hs:759-793``); the fetch
    decision, not a shared range queue, picks the peer for each block. vibe's
    ``node/static_peers.py`` dials, and ``node/n2n_connection.py`` runs the apps.
    """
    remaining = _remaining_uses(ROOT)
    assert not remaining, "\n".join(remaining)


def test_gate_no_legacy_client_or_server_halves() -> None:
    """The legacy chain-sync and block-fetch clients and servers are deleted.

    The node's chain-sync client is ``network/chainsync_client.py`` and its fetch
    client ``network/blockfetch_client.py``; the servers are
    ``chainsync_server.run_chain_sync_headers_server`` and
    ``blockfetch_server.run_block_fetch_server``. The modules keep the states,
    limits, messages and codecs the ported halves use.
    """
    remaining = legacy_definitions(ROOT)
    assert not remaining, "\n".join(remaining)


def test_gate_block_fetch_initiator_keeps_its_budget() -> None:
    """Nothing lifts an ingress budget the registration set.

    ``blockFetchProtocolLimits`` (``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:383-405``)
    gives the block-fetch initiator 23,083,962 bytes; the fetch decision keeps the
    bytes in flight far below it. The legacy outbound path set the initiator's
    ``max_ingress_size`` to 0 (unlimited). The mux's own default of 0 for an
    unregistered budget stays (a parameter default, not an override).
    """
    remaining = ingress_overrides(ROOT)
    assert not remaining, "\n".join(remaining)


def test_gate_no_strict_sync_switch() -> None:
    """``VIBE_STRICT_SYNC`` is gone from the code and the deployments: nothing read it."""
    remaining = env_mentions(ROOT)
    assert not remaining, "\n".join(remaining)


def test_gate_run_wires_the_kernel_and_the_static_peers() -> None:
    """``node/run.py`` builds the kernel, starts its decision thread and dials the peers.

    Haskell: ``initNodeKernel`` forks ``blockFetchLogic`` (``Ouroboros/Consensus/NodeKernel.hs:229-240``)
    and the diffusion layer runs ``mkApps`` per connection; vibe's run builds
    ``init_cardano_block_fetch_kernel``, starts ``start_block_fetch_logic``,
    builds ``mk_initiator_apps`` and runs a ``StaticPeerConnector`` over
    ``static_peers(config)``, with ``CandidatePeerTip`` as forge gate 1's feed and
    the strict block decoders registered at start-up.
    """
    run = _module_path(ROOT, "vibe.cardano.node.run")
    assert run is not None
    missing = sorted(RUN_WIRING - referenced_names(run))
    connector = _module_path(ROOT, "vibe.cardano.node.static_peers")
    if connector is None:
        missing.append("vibe.cardano.node.static_peers does not exist")
    else:
        defined = C2._defined_names(connector)
        missing += [
            f"static_peers defines no {n}"
            for n in ("StaticPeer", "StaticPeerConnector", "static_peers")
            if n not in defined
        ]
    assert not missing, "\n".join(missing)


# ---------------------------------------------------------------------------
# M7.7.11b: the tx-submission outbound stub is gone
# ---------------------------------------------------------------------------

#: The legacy tx-submission client, which announced nothing, deleted by
#: M7.7.11b. The node's client is ``tx_submission_outbound`` (Haskell's
#: ``txSubmissionOutbound``, ``Ouroboros/Network/TxSubmission/Outbound.hs:85-94``),
#: run by ``N2NInitiatorApps.a_tx_submission_client`` (``aTxSubmission2Client``,
#: ``Ouroboros/Consensus/Network/NodeToNode.hs:935-956``).
TX_SUBMISSION_STUB_MODULE = "vibe.cardano.network.txsubmission_protocol"

#: The hot initiators of an outbound connection, by ``labelThisThread`` label
#: (``nodeToNodeProtocols``, ``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:259-334``).
HOT_INITIATORS = frozenset({"ChainSyncClient", "BlockFetchClient", "TxSubmissionClient"})


def _stub_uses(root: Path) -> list[str]:
    legacy = C2.Legacy(frozenset({TX_SUBMISSION_STUB_MODULE}), frozenset(), frozenset())
    uses, errors = C2.scan(root, legacy)
    out = errors + [f"{u.user}: {u.value}" for u in sorted(uses)]
    if _module_path(root, TX_SUBMISSION_STUB_MODULE):
        out.append(f"{TX_SUBMISSION_STUB_MODULE} still exists")
    return out


def test_stub_scan_sees_the_module_and_a_lazy_user(tmp_path: Path) -> None:
    _tree(tmp_path)
    assert _stub_uses(tmp_path) == []
    _write(
        tmp_path,
        f"{VC}/node/static_peers.py",
        "def f():\n    from ..network import txsubmission_protocol\n",
    )
    assert _stub_uses(tmp_path) == [
        "vibe.cardano.node.static_peers: vibe.cardano.network.txsubmission_protocol"
    ]
    _write(tmp_path, f"{VC}/network/txsubmission_protocol.py", "async def run(): ...\n")
    assert f"{TX_SUBMISSION_STUB_MODULE} still exists" in _stub_uses(tmp_path)


def test_gate_no_tx_submission_stub() -> None:
    """The stub client is deleted and nothing imports it (M7.7.11b).

    Every outbound connection runs ``aTxSubmission2Client`` over the node's
    mempool; the inbound bundle runs no tx-submission client.
    """
    remaining = _stub_uses(ROOT)
    assert not remaining, "\n".join(remaining)


def test_gate_tx_submission_client_is_a_hot_initiator() -> None:
    """The connection runner starts the tx-submission client with the hot protocols.

    Haskell's ``nodeToNodeProtocols`` runs ``txSubmissionProtocol`` hot, beside
    chain-sync and block-fetch; ``N2NInitiatorApps`` defines its app.
    """
    conn = _module_path(ROOT, "vibe.cardano.node.n2n_connection")
    apps = _module_path(ROOT, "vibe.cardano.node.n2n_apps")
    assert conn is not None and apps is not None
    tree = ast.parse(conn.read_text())
    hot: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if (
                    isinstance(key, ast.Attribute)
                    and key.attr == "HOT"
                    and isinstance(value, ast.Tuple)
                ):
                    for entry in value.elts:
                        if isinstance(entry, ast.Tuple) and isinstance(
                            entry.elts[0], ast.Constant
                        ):
                            hot.add(entry.elts[0].value)
    assert hot == HOT_INITIATORS, hot
    assert "a_tx_submission_client" in apps.read_text()
