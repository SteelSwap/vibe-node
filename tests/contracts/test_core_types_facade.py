"""One owner per type: every shared type reaches vibe through ``vibe.cardano.core_types``.

Elder Millenial's rule (2026-12-22; long-term plan Plane VNODE-599): a type
is never defined in two toolboxes. The facade re-exports the chosen source
of each type vibe shares with a fork it builds on (Plutus ``Data`` and the
plutus-ledger-api tables from uplc, as in Haskell, where ``Data`` lives in
plutus-core). These checks keep it that way:

* the facade's names are exactly the objects of the sources it names, and it
  re-exports nothing it does not import;
* no vibe file imports a facade name from anywhere but the facade, and none
  imports a module the facade owns wholesale (``uplc.data_codec``,
  ``uplc.ledger_api``) — so switching a source means editing only the facade;
* no vibe file defines a class, function or module-level alias with a facade
  name, so the type cannot quietly gain a second owner;
* the ledger's ``Language`` and plutus-ledger-api's ``PlutusLedgerLanguage``
  (two Haskell types) keep the same constructors in the same order, which is
  what lets them convert by ``int``;
* ``Data`` equality and hashing are Haskell's derived instances (iterative
  ``data_eq``/``data_hash``), also when a record holding ``Data`` is compared;
* pycardano is imported only in ``core_types.py`` (Elder's rule, 2026-12-23,
  decision 1). The legacy importers are named in ``PYCARDANO_LEGACY``, each with
  the plan module that removes it; that list may only shrink.

Scanned: every ``*.py`` under ``src``, ``packages``, ``tests``, ``scripts``,
``infra`` and ``benchmarks``, including imports inside functions. Imports are
followed through module aliases (``import uplc.ast as A; A.PlutusData``,
``from uplc import ast; ast.PlutusConstr``), star imports from uplc are
rejected, and so are constant-string dynamic imports of the owned modules
(``importlib.import_module("uplc.data_codec")``) and ``getattr`` of a facade
name on a uplc module.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from dataclasses import dataclass
from pathlib import Path

import pytest

from vibe.cardano import core_types
from vibe.cardano.core_types import (
    PlutusConstr,
    PlutusInteger,
    PlutusLedgerLanguage,
    PlutusList,
    data_eq,
    data_hash,
)
from vibe.cardano.ledger.core.plutus.language import Language

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
FACADE = "vibe.cardano.core_types"
FACADE_FILE = ROOT / "packages/vibe-cardano/src/vibe/cardano/core_types.py"
SCAN_ROOTS = ("src", "packages", "tests", "scripts", "infra", "benchmarks")
SKIP_PARTS = {".venv", "vendor", "node_modules", "__pycache__", "site"}

#: Modules the facade owns as a whole: nothing in vibe imports them directly.
OWNED_MODULES = ("uplc.data_codec", "uplc.ledger_api")

#: The LedgerDB state-machine test block's payload, not the ledger's Tx.
_LEDGER_DB_TEST_TX = (
    "the LedgerDB state-machine test block's Tx {consumed, produced} "
    "(storage-test Test/Ouroboros/Storage/LedgerDB/StateMachine/TestBlock.hs:74-79)"
)

#: The LedgerDB API's table value type, held compact, not the wire TxOut.
_LEDGER_DB_TXOUT = (
    "the LedgerDB table value type TxOut (LedgerState blk) (ouroboros-consensus "
    "Ledger/Tables/Basics.hs:79), held in its compact in-state form "
    "(ledger.core.tx_out.CompactTxOut), not the wire TxOut"
)

#: Known imports of a facade *name* from another package, each with its reason.
#: Keys are (repo-relative path, module, name).
ALLOWED: dict[tuple[str, str, str], str] = {
    (
        "packages/vibe-cardano/src/vibe/cardano/ledger/eras/byron/chain/utxo.py",
        "vibe.cardano.ledger.eras.byron.chain.common",
        "Address",
    ): "Byron's Cardano.Chain.Common.Address (CC/Address.hs:141-147), not the Shelley-based Addr",
    (
        "packages/vibe-cardano/tests/storage/ledger_db_v2/test_v2_forker.py",
        "vibe.cardano.testing.ledger_db_test_block",
        "Tx",
    ): _LEDGER_DB_TEST_TX,
    (
        "tests/conformance/storage/test_ledger_db_v2_haskell_traces.py",
        "vibe.cardano.testing.ledger_db_test_block",
        "Tx",
    ): _LEDGER_DB_TEST_TX,
    (
        "packages/vibe-cardano/tests/storage/ledger_db_v2/test_snapshot_policy.py",
        "vibe.cardano.testing.ledger_db_test_block",
        "Tx",
    ): _LEDGER_DB_TEST_TX,
    (
        "packages/vibe-cardano/src/vibe/cardano/storage/ledger_db/v2/forker.py",
        "vibe.cardano.storage.ledger_db.api",
        "TxOut",
    ): _LEDGER_DB_TXOUT,
}

#: Definitions that share a facade name but are a different Haskell type, each with its
#: reason. Keys are (repo-relative path, name).
ALLOWED_DEFINITIONS: dict[tuple[str, str], str] = {
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/mempool.py",
        "TxId",
    ): "the txid type variable of ouroboros-network's TxSubmissionMempoolReader txid tx idx m",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/mempool.py",
        "Tx",
    ): "the tx type variable of ouroboros-network's TxSubmissionMempoolReader txid tx idx m",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_tx_monitor/codec.py",
        "TxId",
    ): "the txid type variable of codecLocalTxMonitor (LocalTxMonitor txid tx slot)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_tx_monitor/codec.py",
        "Tx",
    ): "the tx type variable of codecLocalTxMonitor (LocalTxMonitor txid tx slot)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_tx_monitor/type.py",
        "TxId",
    ): "the txid type variable of LocalTxMonitor txid tx slot",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_tx_monitor/type.py",
        "Tx",
    ): "the tx type variable of LocalTxMonitor txid tx slot",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_tx_submission/codec.py",
        "Tx",
    ): "the tx type variable of codecLocalTxSubmission (LocalTxSubmission tx reject)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/node_to_client/local_tx_submission/type.py",
        "Tx",
    ): "the tx type variable of LocalTxSubmission tx reject",
    (
        "packages/vibe-cardano/src/vibe/cardano/ledger/eras/byron/chain/common.py",
        "Address",
    ): "Byron's Cardano.Chain.Common.Address (CC/Address.hs:141-147), not the Shelley-based Addr",
    (
        "packages/vibe-cardano/src/vibe/cardano/ledger/eras/byron/chain/utxo.py",
        "TxIn",
    ): "Byron's Cardano.Chain.UTxO.TxIn, TxInUtxo TxId Word16 (CU/Tx.hs:140-143)",
    (
        "packages/vibe-cardano/src/vibe/cardano/ledger/eras/byron/chain/utxo.py",
        "Tx",
    ): "Byron's Cardano.Chain.UTxO.Tx, UnsafeTx (CU/Tx.hs:55-61)",
    (
        "packages/vibe-cardano/src/vibe/cardano/ledger/eras/byron/chain/utxo.py",
        "TxOut",
    ): "Byron's Cardano.Chain.UTxO.TxOut {txOutAddress, txOutValue} (CU/Tx.hs:187-190)",
    (
        "packages/vibe-cardano/src/vibe/cardano/storage/ledger_db/api.py",
        "TxOut",
    ): _LEDGER_DB_TXOUT,
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/codec.py",
        "TxId",
    ): "the txid type variable of ouroboros-network's codecTxSubmission2 (TxSubmission2 txid tx)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/codec.py",
        "Tx",
    ): "the tx type variable of ouroboros-network's codecTxSubmission2 (TxSubmission2 txid tx)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/inbound_v1.py",
        "TxId",
    ): "the txid type variable of ouroboros-network's txSubmissionInbound (TxSubmission2 txid tx)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/inbound_v1.py",
        "Tx",
    ): "the tx type variable of ouroboros-network's txSubmissionInbound (TxSubmission2 txid tx)",
    (
        "packages/vibe-cardano/src/vibe/cardano/testing/mock_ledger.py",
        "TxIn",
    ): "the mock ledger's type TxIn = (TxId, Int) (ouroboros-consensus Mock/Ledger/UTxO.hs)",
    (
        "packages/vibe-cardano/src/vibe/cardano/testing/mock_ledger.py",
        "TxOut",
    ): "the mock ledger's type TxOut = (Addr, Amount) (ouroboros-consensus Mock/Ledger/UTxO.hs:90)",
    (
        "packages/vibe-cardano/tests/mempool/test_mempool_fairness.py",
        "Tx",
    ): "the mempool test block's Tx {txNumber, txSize} (TestBlock.hs:55-57)",
    (
        "packages/vibe-cardano/tests/network/test_txsubmission_inbound.py",
        "Tx",
    ): "the tx-submission test protocol's Tx txid (Test/Ouroboros/Network/TxSubmission/Types.hs:76-93)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/simple_mempool.py",
        "TxId",
    ): "the txid type variable of ouroboros-network's Mempool.Simple (Mempool m txid tx)",
    (
        "packages/vibe-cardano/src/vibe/cardano/network/txsubmission/simple_mempool.py",
        "Tx",
    ): "the tx type variable of ouroboros-network's Mempool.Simple (Mempool m txid tx)",
    (
        "packages/vibe-cardano/tests/network/test_txsubmission_outbound.py",
        "Tx",
    ): "the tx-submission test protocol's Tx txid (Test/Ouroboros/Network/TxSubmission/Types.hs:76-93)",
    (
        "packages/vibe-cardano/src/vibe/cardano/testing/ledger_db_test_block.py",
        "Tx",
    ): _LEDGER_DB_TEST_TX,
}

# --- the pycardano legacy allowlist (the one place to edit) ---------------------------
#
# Elder Millenial's rule (2026-12-23, decision 1): the pycardano fork owns the shared
# wire/state types and reaches vibe only through the facade, so pycardano may be
# imported only in core_types.py. The files below predate the rule. Each one is
# deleted, or moved onto the facade, by the module named, and no other PR edits it
# to satisfy this guard. The list may only shrink:
#
# * a file that imports pycardano and is not listed here fails the guard;
# * an entry whose file is gone or no longer imports pycardano fails (delete it);
# * an entry whose owning module has merged (its docs/status/<module>.toml exists)
#   while the file still imports pycardano fails;
# * the list's length must equal PYCARDANO_LEGACY_CEILING: lower the ceiling in the
#   same change that removes an entry, so adding one needs a visible raise (never do).
#
# Keys are repo-relative paths; values are the registry id of the module that
# removes the pycardano import (rework plan §6, the global cleanup ledger).
_VC = "packages/vibe-cardano/src/vibe/cardano"
_VT = "packages/vibe-cardano/tests"
PYCARDANO_LEGACY: dict[str, str] = {
    # The flat pycardano tx validators; deleted function by function, the files
    # gone by conway-ledger-mempool (rework plan, cleanup ledger).
    f"{_VC}/ledger/allegra_mary.py": "m7.4.21",
    f"{_VC}/ledger/alonzo.py": "m7.4.21",
    f"{_VC}/ledger/babbage.py": "m7.4.21",
    f"{_VC}/ledger/shelley.py": "m7.4.21",
    # The Byron ledger belongs to the byron-genesis system (byron-ledger-pbft, which
    # is DEFER-LOW), not to the Shelley-family legacy removal.
    f"{_VC}/ledger/byron.py": "m7.4.27",
    # The live legacy ledger state; ledger-legacy-removal deletes it.
    f"{_VC}/ledger/delegation.py": "m7.4.26",
    f"{_VC}/ledger/shelley_delegation.py": "m7.4.26",
    f"{_VC}/ledger/stake_credential.py": "m7.4.26",
    f"{_VC}/consensus/epoch_boundary.py": "m7.4.26",
    # The positional ledger decoders of the Mithril bootstrap (PoolParams).
    f"{_VC}/sync/mithril.py": "m7.4.26",
    # The replay crutch; chaindb-cutover deletes it.
    f"{_VC}/sync/replay.py": "m7.6.9",
    # The pycardano mempool decode; ledger-supports-mempool deletes it.
    f"{_VC}/mempool/validator.py": "m7.8.9",
    # The legacy block/transaction decode path.
    f"{_VC}/serialization/transaction.py": "m7.1.14",
    # Tests of the legacy files above, deleted with them. A test that imports a flat
    # validator (ledger/{shelley,allegra_mary,alonzo,babbage,conway}.py) must be gone
    # when that file is, so it carries m7.4.21 even where an earlier module deletes it.
    f"{_VT}/ledger/test_conway_certs.py": "m7.4.26",
    f"{_VT}/ledger/test_delegation_state.py": "m7.4.26",
    f"{_VT}/ledger/test_ledger_parity.py": "m7.4.21",
    f"{_VT}/ledger/test_stake_credential.py": "m7.4.26",
    f"{_VT}/sync/test_mithril_pool_params.py": "m7.4.26",
    f"{_VT}/mempool/test_mempool_validation.py": "m7.8.9",
    "tests/property/test_era_type_roundtrips.py": "m7.4.21",
    "tests/property/test_ledger_props.py": "m7.4.21",
    "tests/unit/test_allegra_mary.py": "m7.4.21",
    "tests/unit/test_allegra_mary_gaps.py": "m7.4.21",
    "tests/unit/test_alonzo.py": "m7.4.21",
    "tests/unit/test_alonzo_audit.py": "m7.4.21",
    "tests/unit/test_alonzo_utxow_failures.py": "m7.4.21",
    "tests/unit/test_alonzo_valid_bbody.py": "m7.4.21",
    "tests/unit/test_babbage.py": "m7.4.21",
    "tests/unit/test_babbage_audit.py": "m7.4.21",
    "tests/unit/test_byron_rules.py": "m7.4.27",
    "tests/unit/test_byron_types.py": "m7.4.27",
    "tests/unit/test_shelley_pool_lifecycle.py": "m7.4.21",
    "tests/unit/test_shelley_rules.py": "m7.4.21",
    "tests/unit/test_shelley_witness_gaps.py": "m7.4.21",
    "tests/unit/test_block_body.py": "m7.1.14",
    "tests/property/test_cbor_roundtrip.py": "m7.1.14",
    # Records main's pre-m7.1.1c legacy CBOR baseline in the old environment.
    f"{_VT}/serialization/golden/record_legacy_cbor_baseline.py": "m7.1.14",
    # Its txin and credential candidates measure the facade's types since m7.1.4; the
    # txout candidate still builds pycardano's TransactionOutput and Value until
    # value-txout puts them behind the facade.
}
PYCARDANO_LEGACY_CEILING = 37


def _facade_sources() -> dict[str, tuple[str, str]]:
    """``name -> (source module, source name)`` for every ``from M import N [as A]``."""
    out: dict[str, tuple[str, str]] = {}
    for node in ast.parse(FACADE_FILE.read_text()).body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module != "__future__":
            for a in node.names:
                out[a.asname or a.name] = (node.module, a.name)
    return out


SOURCE_NAMES = _facade_sources()
SOURCES = {name: module for name, (module, _) in SOURCE_NAMES.items()}
NAMES = frozenset(core_types.__all__)


def _vibe_files() -> list[Path]:
    files = []
    for top in SCAN_ROOTS:
        for f in (ROOT / top).rglob("*.py"):
            rel = f.relative_to(ROOT)
            if SKIP_PARTS.isdisjoint(rel.parts) and f != FACADE_FILE:
                files.append(f)
    return sorted(files)


FILES = _vibe_files()


def _rel_src(f: Path) -> tuple[str, str]:
    return str(f.relative_to(ROOT)), f.read_text()


def _module_of(rel: str) -> str:
    """Dotted module of the repo-relative path ``rel``, for relative imports (best effort)."""
    parts = Path(rel).with_suffix("").parts
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    return ".".join(parts)


def _resolve(node: ast.ImportFrom, rel: str) -> str:
    if not node.level:
        return node.module or ""
    pkg = _module_of(rel).split(".")
    if Path(rel).name != "__init__.py":
        pkg = pkg[:-1]
    pkg = pkg[: len(pkg) - (node.level - 1)]
    return ".".join(pkg + ([node.module] if node.module else []))


def _owned(module: str) -> bool:
    return any(module == m or module.startswith(m + ".") for m in OWNED_MODULES)


def _dotted(node: ast.expr) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _uplc(module: str) -> bool:
    return module == "uplc" or module.startswith("uplc.")


def _uplc_bindings(tree: ast.Module, rel: str) -> dict[str, str]:
    """Local names bound to a uplc module anywhere in the file, ``name -> module``.

    ``import uplc.ast`` binds ``uplc``; ``import uplc.ast as A`` binds ``A``;
    ``from uplc import ast`` binds ``ast`` (a module or a name of ``uplc``'s
    package ``__init__``; both count, so the attribute check sees through it).
    File-wide, not scope-aware: a uplc binding of a name wins over others.
    """
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if _uplc(a.name):
                    if a.asname:
                        out[a.asname] = a.name
                    else:
                        out["uplc"] = "uplc"
        elif isinstance(node, ast.ImportFrom):
            module = _resolve(node, rel)
            if _uplc(module):
                for a in node.names:
                    if a.name != "*":
                        out[a.asname or a.name] = f"{module}.{a.name}"
    return out


def _import_target(node: ast.Call) -> str | None:
    """The constant module string of ``importlib.import_module(...)`` or ``__import__(...)``."""
    func = _dotted(node.func)
    if func not in ("importlib.import_module", "import_module", "__import__"):
        return None
    if (
        node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ):
        return node.args[0].value
    return None


def _import_violations(rel: str, src: str) -> list[str]:
    tree = ast.parse(src, filename=rel)
    legacy = rel in PYCARDANO_LEGACY
    bound = {"uplc": "uplc", **_uplc_bindings(tree, rel)}
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _resolve(node, rel)
            for a in node.names:
                full = f"{module}.{a.name}"
                if _owned(module) or _owned(full):
                    bad.append(f"{rel}:{node.lineno}: from {module} import {a.name}")
                elif a.name == "*" and _uplc(module):
                    bad.append(f"{rel}:{node.lineno}: from {module} import *")
                elif a.name in NAMES and module != FACADE:
                    # A legacy pycardano importer (PYCARDANO_LEGACY) predates the facade's
                    # pycardano names; the pycardano guard below holds it to its owner.
                    if legacy and module.split(".")[0] == "pycardano":
                        continue
                    if (rel, module, a.name) not in ALLOWED:
                        bad.append(f"{rel}:{node.lineno}: {a.name} from {module}")
        elif isinstance(node, ast.Import):
            bad += [f"{rel}:{node.lineno}: import {a.name}" for a in node.names if _owned(a.name)]
        elif isinstance(node, ast.Attribute) and node.attr in NAMES:
            dotted = _dotted(node)
            root = dotted.split(".")[0] if dotted else None
            if root in bound:
                bad.append(f"{rel}:{node.lineno}: {dotted} ({root} is {bound[root]})")
        elif isinstance(node, ast.Call):
            target = _import_target(node)
            if target and _owned(target):
                bad.append(f"{rel}:{node.lineno}: dynamic import of {target}")
            elif (
                _dotted(node.func) == "getattr"
                and len(node.args) >= 2
                and _dotted(node.args[0]) is not None
                and _dotted(node.args[0]).split(".")[0] in bound
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in NAMES
            ):
                bad.append(f"{rel}:{node.lineno}: getattr(..., {node.args[1].value!r})")
    return bad


def _definition_violations(rel: str, src: str) -> list[str]:
    tree = ast.parse(src, filename=rel)
    found = [
        (n.lineno, "class", n.name)
        for n in ast.walk(tree)
        if isinstance(n, ast.ClassDef) and n.name in NAMES
    ]
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in NAMES:
            found.append((n.lineno, "def", n.name))
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, ast.AnnAssign):
            targets = [n.target]
        elif isinstance(n, ast.TypeAlias):
            targets = [n.name]
        else:
            targets = []
        found += [
            (n.lineno, "=", t.id) for t in targets if isinstance(t, ast.Name) and t.id in NAMES
        ]
    return [
        f"{rel}:{line}: class {name}"
        if kind == "class"
        else f"{rel}:{line}: def {name}"
        if kind == "def"
        else f"{rel}:{line}: {name} = ..."
        for line, kind, name in found
        if (rel, name) not in ALLOWED_DEFINITIONS
    ]


# --- the facade itself ----------------------------------------------------------------


def test_facade_names_are_the_source_objects():
    """Each re-export is the very object of the source the facade imports it from."""
    assert SOURCES, "the facade imports nothing"
    for name, (module, source) in SOURCE_NAMES.items():
        assert getattr(core_types, name) is getattr(importlib.import_module(module), source), name


def test_facade_exports_what_it_imports():
    """``__all__`` is the imported names plus the facade's own ``DATA_TYPES`` tuple."""
    assert NAMES == set(SOURCES) | {"DATA_TYPES"}
    assert set(core_types.DATA_TYPES) == {
        getattr(core_types, n)
        for n in ("PlutusConstr", "PlutusMap", "PlutusList", "PlutusInteger", "PlutusByteString")
    }


def test_plutus_data_comes_from_plutus_core_port():
    """Plutus ``Data`` lives in plutus-core in Haskell, so its owner is the uplc fork."""
    for name in ("PlutusData", "PlutusConstr", "PlutusMap", "PlutusList", "PlutusInteger"):
        assert SOURCES[name] == "uplc.ast"
    for name in ("data_eq", "data_hash", "encode_data", "decode_data", "memory_usage"):
        assert SOURCES[name] == "uplc.data_codec"


#: The ledger's shared wire/state types: the pycardano fork's, under their Haskell names
#: (decision 1, 2026-12-23; the lean types of fork PR #15).
LEDGER_CORE_TYPES = {
    "KeyHash": ("pycardano.hash", "VerificationKeyHash"),
    "ScriptHash": ("pycardano.hash", "ScriptHash"),
    "TxId": ("pycardano.hash", "TransactionId"),
    "DataHash": ("pycardano.hash", "DatumHash"),
    "TxAuxDataHash": ("pycardano.hash", "AuxiliaryDataHash"),
    "ScriptIntegrityHash": ("pycardano.hash", "ScriptDataHash"),
    "VRFVerKeyHash": ("pycardano.hash", "VrfKeyHash"),
    "Credential": ("pycardano.certificate", "StakeCredential"),
    "TxIn": ("pycardano.transaction", "TransactionInput"),
    "Tx": ("pycardano.transaction", "Transaction"),
    "WitVKey": ("pycardano.witness", "VerificationKeyWitness"),
    "BootstrapWitness": ("pycardano.witness", "BootstrapWitness"),
    "decode_context": ("pycardano._strict", "decode_context"),
    "Address": ("pycardano.address", "Address"),
    "TxBody": ("pycardano.transaction", "TransactionBody"),
    "TxOut": ("pycardano.transaction", "TransactionOutput"),
    "Value": ("pycardano.transaction", "Value"),
    "MultiAsset": ("pycardano.transaction", "MultiAsset"),
    "TxWits": ("pycardano.witness", "TransactionWitnessSet"),
    "TxAuxData": ("pycardano.metadata", "AuxiliaryData"),
    "original_cbor": ("pycardano.serialization", "original_cbor"),
}


def test_ledger_core_types_come_from_the_pycardano_fork():
    """Each shared ledger type is the fork's, re-exported under its Haskell name."""
    for name, source in LEDGER_CORE_TYPES.items():
        assert SOURCE_NAMES[name] == source, name


#: plutus-ledger-api's script-context modules, re-exported as namespaces named after the
#: Haskell modules (``import qualified PlutusLedgerApi.V1 as PV1``; m7.5.9a).
LEDGER_API_NAMESPACES = {
    "ledger_api_v1": ("uplc.ledger_api", "v1"),
    "ledger_api_v2": ("uplc.ledger_api", "v2"),
    "ledger_api_v3": ("uplc.ledger_api", "v3"),
}


def test_ledger_api_namespaces_are_the_fork_modules():
    """``ledger_api_v1``/``_v2``/``_v3`` are ``PlutusLedgerApi.V1``/``V2``/``V3`` from the uplc fork.

    V2 re-exports V1's types except the ones ``PlutusLedgerApi.V2`` redefines (the V2
    ``TxOut``, ``TxInInfo``, ``TxInfo`` and ``ScriptContext``), so one Haskell type is one
    Python class across the two namespaces.
    """
    for name, source in LEDGER_API_NAMESPACES.items():
        assert SOURCE_NAMES[name] == source, name
    v1, v2 = core_types.ledger_api_v1, core_types.ledger_api_v2
    redefined = {"TxOut", "TxInInfo", "TxInfo", "ScriptContext"}
    for name in v1.__all__:
        if not isinstance(getattr(v1, name), type):
            continue  # helper functions (posix_time_range_from_data) are not re-exported
        if name in redefined:
            assert getattr(v2, name) is not getattr(v1, name), name
        else:
            assert getattr(v2, name) is getattr(v1, name), name
    assert {"OutputDatum", "NoOutputDatum", "OutputDatumHash", "OutputDatumInline"} <= set(
        v2.__all__
    )
    # V3 (m7.5.9b) re-exports V2's types, except the ones ``PlutusLedgerApi.V3`` redefines.
    v3 = core_types.ledger_api_v3
    redefined_v3 = {
        "TxId",
        "TxOutRef",
        "TxInInfo",
        "TxInfo",
        "ScriptPurpose",
        "Spending",
        "Minting",
        "Rewarding",
        "Certifying",
        "ScriptContext",
    }
    for name in v2.__all__:
        if not isinstance(getattr(v2, name), type) or not hasattr(v3, name):
            continue
        if name in redefined_v3:
            assert getattr(v3, name) is not getattr(v2, name), name
        else:
            assert getattr(v3, name) is getattr(v2, name), name
    assert {"TxOut", "Address", "Value", "Lovelace"} <= set(v3.__all__)
    assert not hasattr(v3, "DCert"), "V3 has TxCert, not V1's DCert"


# --- nobody bypasses the facade -------------------------------------------------------


def test_no_vibe_import_bypasses_the_facade():
    bad = [v for f in FILES for v in _import_violations(*_rel_src(f))]
    assert not bad, (
        "import these from vibe.cardano.core_types (one owner per type, VNODE-599): "
        + "; ".join(bad)
    )


def test_no_vibe_definition_shadows_a_facade_name():
    bad = [v for f in FILES for v in _definition_violations(*_rel_src(f))]
    assert not bad, (
        "vibe defines a name the core-types facade already owns; use the facade's: "
        + "; ".join(bad)
    )


def test_definition_allowlist_entries_still_exist():
    """A stale definition exemption would hide a future second owner."""
    for path, name in ALLOWED_DEFINITIONS:
        tree = ast.parse((ROOT / path).read_text())
        # The same top-level forms the definition scanner reports.
        assert any(
            isinstance(n, ast.Assign)
            and any(getattr(t, "id", None) == name for t in n.targets)
            or isinstance(n, ast.AnnAssign)
            and getattr(n.target, "id", None) == name
            or isinstance(n, ast.TypeAlias)
            and n.name.id == name
            or isinstance(n, (ast.ClassDef, ast.FunctionDef))
            and n.name == name
            for n in tree.body
        ), (path, name)


def test_allowlist_entries_still_exist():
    """A stale allowlist entry would hide a future bypass, so each must still match."""
    for path, module, name in ALLOWED:
        tree = ast.parse((ROOT / path).read_text())
        assert any(
            isinstance(n, ast.ImportFrom)
            and n.module == module
            and any(a.name == name for a in n.names)
            for n in ast.walk(tree)
        ), (path, module, name)


def test_the_scanner_sees_a_bypass():
    """Self-check of the scanner on synthetic sources."""
    src = (
        "from uplc.ast import PlutusData, Program\n"
        "from uplc import data_codec\n"
        "import uplc.ledger_api.versions\n"
        "def f():\n"
        "    from uplc.data_codec import encode_data\n"
        "    return uplc.ast.PlutusConstr\n"
        "class PlutusMap: ...\n"
        "PlutusLedgerLanguage = int\n"
    )
    imports = _import_violations("tests/contracts/probe.py", src)
    defs = _definition_violations("tests/contracts/probe.py", src)
    assert len(imports) == 5, imports
    assert len(defs) == 2, defs


@pytest.mark.parametrize(
    "src",
    [
        "import uplc.ast as A\nx = A.PlutusData\n",
        "from uplc import ast\nx = ast.PlutusConstr\n",
        "def f():\n    from uplc import ast as u\n    return u.PlutusMap([])\n",
        "from uplc.ast import *\n",
        "import importlib\nm = importlib.import_module('uplc.data_codec')\n",
        "from importlib import import_module\nm = import_module('uplc.ledger_api.versions')\n",
        "m = __import__('uplc.data_codec')\n",
        "import uplc.ast as A\nx = getattr(A, 'PlutusList')\n",
        "import uplc\nx = uplc.ast.PlutusInteger(1)\n",
    ],
)
def test_the_scanner_sees_an_aliased_bypass(src):
    """Module aliases, star imports and dynamic imports cannot slip past the scanner."""
    assert len(_import_violations("tests/contracts/probe.py", src)) == 1, src


def test_the_scanner_ignores_non_uplc_names():
    """The stdlib ``ast`` module and non-facade uplc names are not bypasses."""
    src = (
        "import ast\n"
        "from uplc.ast import Program\n"
        "from uplc.tools import flatten\n"
        "x = ast.PlutusData\n"
        "y = Program\n"
        "import importlib\n"
        "m = importlib.import_module('uplc.tools')\n"
    )
    assert _import_violations("tests/contracts/probe.py", src) == []


# --- pycardano is imported only by the facade -----------------------------------------

REGISTRY = ROOT / "docs/status/registry.toml"
STATUS_DIR = ROOT / "docs/status"


def _pycardano_import_lines(src: str, rel: str) -> list[int]:
    """Lines of every import of pycardano: ``import``, ``from``, or a constant dynamic import."""
    lines = []
    for node in ast.walk(ast.parse(src, filename=rel)):
        if isinstance(node, ast.Import):
            lines += [node.lineno for a in node.names if a.name.split(".")[0] == "pycardano"]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module and node.module.split(".")[0] == "pycardano":
                lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            target = _import_target(node)
            if target and target.split(".")[0] == "pycardano":
                lines.append(node.lineno)
    return lines


def _pycardano_importers() -> dict[str, list[int]]:
    out = {}
    for f in [*FILES, ROOT / "conftest.py"]:
        rel, src = _rel_src(f)
        if lines := _pycardano_import_lines(src, rel):
            out[rel] = lines
    return out


PYCARDANO_IMPORTERS = _pycardano_importers()


def test_pycardano_is_imported_only_by_the_facade():
    """Elder's rule (decision 1): pycardano is imported only in ``core_types.py``."""
    bad = [
        f"{rel}:{lines}"
        for rel, lines in sorted(PYCARDANO_IMPORTERS.items())
        if rel not in PYCARDANO_LEGACY
    ]
    assert not bad, (
        "pycardano may be imported only in vibe.cardano.core_types; re-export what "
        "you need there and import it from the facade: " + "; ".join(bad)
    )


def test_pycardano_legacy_list_only_shrinks():
    """Every legacy entry still imports pycardano, and the list never grows."""
    assert len(PYCARDANO_LEGACY) <= PYCARDANO_LEGACY_CEILING, (
        "the pycardano legacy allowlist may only shrink; import through the facade"
    )
    assert len(PYCARDANO_LEGACY) == PYCARDANO_LEGACY_CEILING, (
        f"lower PYCARDANO_LEGACY_CEILING to {len(PYCARDANO_LEGACY)} with the removed entries"
    )
    stale = sorted(set(PYCARDANO_LEGACY) - set(PYCARDANO_IMPORTERS))
    assert not stale, f"no longer import pycardano; delete their entries: {stale}"


def test_pycardano_legacy_owners_have_not_merged():
    """Each entry names a plan module that has not merged yet (no status file)."""
    import tomllib

    modules = {m["id"] for m in tomllib.loads(REGISTRY.read_text())["module"]}
    unknown = sorted({o for o in PYCARDANO_LEGACY.values() if o not in modules})
    assert not unknown, f"not registry modules: {unknown}"
    overdue = sorted(
        rel for rel, owner in PYCARDANO_LEGACY.items() if (STATUS_DIR / f"{owner}.toml").exists()
    )
    assert not overdue, f"their owning module merged but they still import pycardano: {overdue}"


@pytest.mark.parametrize(
    "src",
    [
        "import pycardano\n",
        "import pycardano.hash as h\n",
        "from pycardano import Address\n",
        "def f():\n    from pycardano.certificate import PoolParams\n",
        "import importlib\nm = importlib.import_module('pycardano.address')\n",
        "m = __import__('pycardano')\n",
    ],
)
def test_the_scanner_sees_a_pycardano_import(src):
    assert len(_pycardano_import_lines(src, "tests/contracts/probe.py")) == 1, src


def test_the_scanner_ignores_other_pycardano_mentions():
    src = "import pycardano_extra\nx = 'pycardano'\n# import pycardano\nfrom . import pycardano\n"
    assert _pycardano_import_lines(src, "tests/contracts/probe.py") == []


# --- two Haskell enums, one ordering --------------------------------------------------


def test_ledger_language_and_plutus_ledger_language_agree():
    """``Cardano.Ledger.Plutus.Language`` and ``PlutusLedgerApi.Common.Versions.PlutusLedgerLanguage``.

    Each is checked against its own Haskell source (``test_contracts.py`` for
    the ledger's, the uplc fork's suite for plutus-ledger-api's); this pins
    that their constructors and ``fromEnum`` values stay identical.
    """
    assert [(m.name, m.value) for m in Language] == [
        (m.name, m.value) for m in PlutusLedgerLanguage
    ]
    assert Language is not PlutusLedgerLanguage


# --- Data equality is Haskell's derived Eq --------------------------------------------


@dataclass(frozen=True, slots=True)
class _Holder:
    datum: object


def test_data_equality_is_data_eq_at_any_depth():
    """Ledger records holding ``Data`` compare with ``data_eq`` and hash with ``data_hash``."""
    depth = 50_000
    a = b = PlutusInteger(0)
    for _ in range(depth):
        a = PlutusList([a])
        b = PlutusList([b])
    assert data_eq(a, b) and _Holder(a) == _Holder(b)
    assert hash(a) == data_hash(a) == data_hash(b)
    assert not data_eq(PlutusConstr(0, [a]), PlutusConstr(1, [a]))
    assert inspect.getsourcefile(type(a)) == inspect.getsourcefile(core_types.PlutusData)
