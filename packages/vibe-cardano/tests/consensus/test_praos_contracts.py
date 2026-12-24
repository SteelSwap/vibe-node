"""The m7.3.0a Praos/header contracts against the Haskell 11.2.4 sources they copy.

Each check reads the vendored Haskell module (``vendor/ouroboros-consensus`` at
``release-ouroboros-consensus-5.5.0.0``, ``vendor/cardano-ledger-protocol`` at
``cardano-protocol-0.2.0.3`` and ``vendor/cardano-ledger`` at
``cardano-ledger-conway-1.24.0.2``, ``vendor/pins.toml``) and compares it with
the Python contract:

* every record (``PraosState``, ``PraosParams``, ``HeaderView``,
  ``PraosLedgerView``, ``PraosTiebreakerView``, ``KESInfo``, the ``HotKey``
  record, ``AnnTip``, ``HeaderState``, ``Forecast``, ...) has one Python member
  per Haskell field, same (snake_case) name, same order;
* every constructor of the sum types (``PraosValidationErr``,
  ``HeaderEnvelopeError``, ``EnvelopeError``, ``KESStatus``,
  ``VRFTiebreakerFlavor``, ``CompareResult``, ...) has a Python class with the
  same number of fields, unless excluded here with a reason;
* every export of ``Ouroboros.Consensus.Protocol.Praos``, ``.Praos.Views``,
  ``.Praos.Common``, ``.Ledger.HotKey`` and ``Ouroboros.Consensus.Forecast`` is
  present or excluded with a reason, so a Haskell bump that adds one fails;
* every public symbol's docstring cites its Haskell source as ``(X:a-b)``, and
  the cited line range of the cited file contains one of the Haskell names the
  docstring quotes, so a citation cannot drift from the 11.2.4 source.

A missing vendor checkout is an error, not a skip
(``git submodule update --init vendor/ouroboros-consensus vendor/cardano-ledger
vendor/cardano-ledger-protocol``).
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import re
from pathlib import Path
from types import ModuleType

import pytest

from vibe.cardano.consensus import forecast, header_validation
from vibe.cardano.consensus.protocol import abstract, hotkey, leader, praos, praos_common
from vibe.cardano.consensus.shelley import block as shelley_block
from vibe.cardano.consensus.shelley import integrity

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
OC = ROOT / "vendor/ouroboros-consensus"
CORE = OC / "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"
PROTO = (
    OC
    / "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol"
)
SHELLEY = OC / "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley"
LEDGER_PROTOCOL = (
    ROOT / "vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol"
)
LEDGER = ROOT / "vendor/cardano-ledger/libs"

PRAOS_HS = PROTO / "Praos.hs"
VIEWS_HS = PROTO / "Praos/Views.hs"
COMMON_HS = PROTO / "Praos/Common.hs"
HOTKEY_HS = PROTO / "Ledger/HotKey.hs"
ABSTRACT_HS = CORE / "Protocol/Abstract.hs"
SECURITY_PARAM_HS = CORE / "Config/SecurityParam.hs"
HV_HS = CORE / "HeaderValidation.hs"
HSH_HS = CORE / "HeaderStateHistory.hs"
FORECAST_HS = CORE / "Forecast.hs"
BLOCK_HS = SHELLEY / "Ledger/Block.hs"
ENVELOPE_HS = SHELLEY / "Protocol/EnvelopeChecks.hs"
BLOCK_HEADER_HS = LEDGER_PROTOCOL / "TPraos/BlockHeader.hs"
NON_INTEGRAL_HS = LEDGER / "non-integral/src/Cardano/Ledger/NonIntegral.hs"

CONTRACTS: list[ModuleType] = [
    abstract,
    praos,
    praos_common,
    leader,
    hotkey,
    header_validation,
    shelley_block,
    integrity,
    forecast,
]


# ---------------------------------------------------------------------------
# A small reader for Haskell declarations
# ---------------------------------------------------------------------------


def _read(path: Path) -> str:
    if not path.exists():
        pytest.fail(f"{path.relative_to(ROOT)} missing: run git submodule update --init")
    return path.read_text()


def _source(path: Path) -> str:
    """The module text without comments (``--`` to end of line, ``{- -}`` blocks)."""
    text = re.sub(r"\{-.*?-\}", "", _read(path), flags=re.S)
    return re.sub(r"--.*", "", text)


def _record_fields(path: Path, constructor: str) -> list[str]:
    """Field names of the record built by ``constructor { ... }``, in order."""
    src = _source(path)
    for m in re.finditer(rf"\b{re.escape(constructor)}\s*\{{(.*?)\}}", src, flags=re.S):
        if "::" in m.group(1):  # the declaration, not a pattern or a construction
            return [
                f.group(1) for f in re.finditer(r"(?:^|,)\s*(\w+)\s*::", m.group(1), flags=re.M)
            ]
    raise AssertionError(f"record constructor {constructor} not found in {path.name}")


def _arity(alt: str) -> int:
    """The number of fields of one constructor alternative ``C t1 !(t2 a) ...``."""
    rest = alt.strip().partition(" ")[2]
    while re.search(r"\([^()]*\)|\[[^\[\]]*\]", rest):
        rest = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", "X", rest)
    return len(rest.replace("!", " ").split())


def _constructors(path: Path, name: str) -> dict[str, int]:
    """Constructor name to arity for ``data name``."""
    src = _source(path)
    m = re.search(rf"^data {re.escape(name)}\b.*?(?=^\S)", src + "\nEOF", flags=re.S | re.M)
    assert m, f"data {name} not found in {path.name}"
    decl = m.group(0).split("deriving")[0]
    if re.match(rf"data {re.escape(name)}\b[^=\n]*\bwhere\s*$", decl.split("\n")[0]):
        # GADT syntax: ``C :: t1 -> t2 -> T``; the arity is the number of arrows.
        sigs = re.findall(r"^\s+(\w+)\s*::(.*?)(?=^\s+\w+\s*::|\Z)", decl, flags=re.S | re.M)
        return {c: len(re.findall(r"->", sig.split("=>")[-1])) for c, sig in sigs}
    rest = decl.partition("=")[2]
    out: dict[str, int] = {}
    for alt in rest.split("|"):
        if alt.strip():
            out[alt.split()[0]] = _arity(alt)
    return out


def _exports(path: Path) -> set[str]:
    """Names in the module's export list (``(..)`` dropped)."""
    src = _source(path)
    header = src[src.index("module ") : src.index(") where")]
    header = header[header.index("(") + 1 :]
    header = re.sub(r"\([^()]*\)", "", header)
    return {n.strip() for n in header.split(",") if n.strip()}


def _snake(name: str) -> str:
    """``praosStateOCertCounters`` -> ``praos_state_ocert_counters``."""
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()
    return s.replace("o_cert", "ocert")


def _members(cls: type) -> list[str]:
    if dataclasses.is_dataclass(cls):
        return [f.name for f in dataclasses.fields(cls)]
    return [k for k, v in vars(cls).items() if not k.startswith("_") and callable(v)]


# ---------------------------------------------------------------------------
# Records: one Python member per Haskell field, same order
# ---------------------------------------------------------------------------

RECORDS = [
    (PRAOS_HS, "PraosFields", praos.PraosFields),
    (PRAOS_HS, "PraosToSign", praos.PraosToSign),
    (PRAOS_HS, "PraosParams", praos.PraosParams),
    (PRAOS_HS, "PraosIsLeader", praos.PraosIsLeader),
    (PRAOS_HS, "PraosConfig", praos.PraosConfig),
    (PRAOS_HS, "PraosState", praos.PraosState),
    (PRAOS_HS, "TickedPraosState", praos.TickedPraosState),
    (VIEWS_HS, "HeaderView", praos.HeaderView),
    (VIEWS_HS, "PraosLedgerView", praos.PraosLedgerView),
    (COMMON_HS, "MaxMajorProtVer", praos_common.MaxMajorProtVer),
    (COMMON_HS, "PraosTiebreakerView", praos_common.PraosTiebreakerView),
    (COMMON_HS, "PraosCanBeLeader", praos_common.PraosCanBeLeader),
    (COMMON_HS, "PraosNonces", praos_common.PraosNonces),
    (HOTKEY_HS, "KESInfo", hotkey.KESInfo),
    (HOTKEY_HS, "HotKey", hotkey.HotKey),
    (ABSTRACT_HS, "Comparing", abstract.Comparing),
    (ABSTRACT_HS, "SelectView", abstract.SelectView),
    (SECURITY_PARAM_HS, "SecurityParam", abstract.SecurityParam),
    (HV_HS, "AnnTip", header_validation.AnnTip),
    (HV_HS, "HeaderState", header_validation.HeaderState),
    (HV_HS, "TickedHeaderState", header_validation.TickedHeaderState),
    (HV_HS, "HeaderWithTime", header_validation.HeaderWithTime),
    (HSH_HS, "HeaderStateWithTime", header_validation.HeaderStateWithTime),
    (FORECAST_HS, "Forecast", forecast.Forecast),
    (FORECAST_HS, "OutsideForecastRange", forecast.OutsideForecastRange),
    (BLOCK_HS, "ShelleyBlock", shelley_block.ShelleyBlock),
    (BLOCK_HS, "ShelleyHeader", shelley_block.ShelleyHeader),
    (ENVELOPE_HS, "EnvelopeHeaderView", shelley_block.EnvelopeHeaderView),
    (BLOCK_HEADER_HS, "UnsafeBoundedNatural", leader.BoundedNatural),
]


@pytest.mark.parametrize(("path", "constructor", "cls"), RECORDS, ids=[r[1] for r in RECORDS])
def test_record_fields_match_haskell(path: Path, constructor: str, cls: type) -> None:
    assert _members(cls) == [_snake(f) for f in _record_fields(path, constructor)]


# ---------------------------------------------------------------------------
# Sum types: one Python class per constructor, same arity
# ---------------------------------------------------------------------------

#: Haskell constructors with a different Python name.
RENAMED = {
    ("HeaderError", "HeaderEnvelopeError"): "HeaderEnvelopeFailure",
}

#: Haskell constructors not mirrored, with the reason.
EXCLUDED_CONSTRUCTORS = {
    ("PraosCredentialsSource", "PraosCredentialsAgent"): "the KES agent is NEW (plan §7.2)",
}

SUM_TYPES = [
    (PRAOS_HS, "PraosValidationErr", praos, praos.PraosValidationErr),
    (PRAOS_HS, "PraosCannotForge", praos, None),
    (COMMON_HS, "PraosReasonForSwitch", praos_common, None),
    (COMMON_HS, "VRFTiebreakerFlavor", praos_common, None),
    (COMMON_HS, "PraosCredentialsSource", praos_common, None),
    (HOTKEY_HS, "KESStatus", hotkey, None),
    (HOTKEY_HS, "KESEvolutionError", hotkey, None),
    (ABSTRACT_HS, "ShouldSwitch", abstract, None),
    (ABSTRACT_HS, "SelectViewReasonForSwitch", abstract, None),
    (HV_HS, "HeaderEnvelopeError", header_validation, header_validation.HeaderEnvelopeError),
    (HV_HS, "HeaderError", header_validation, header_validation.HeaderError),
    (ENVELOPE_HS, "EnvelopeError", shelley_block, shelley_block.EnvelopeError),
    (NON_INTEGRAL_HS, "CompareResult", leader, None),
]


@pytest.mark.parametrize(
    ("path", "name", "module", "base"), SUM_TYPES, ids=[s[1] for s in SUM_TYPES]
)
def test_constructors_match_haskell(
    path: Path, name: str, module: ModuleType, base: type | None
) -> None:
    for con, arity in _constructors(path, name).items():
        if (name, con) in EXCLUDED_CONSTRUCTORS:
            assert not hasattr(module, con), f"{con} is excluded but defined"
            continue
        py = getattr(module, RENAMED.get((name, con), con), None)
        assert py is not None, f"{name}.{con} has no Python class"
        assert dataclasses.is_dataclass(py), f"{con} is not a dataclass"
        assert len(dataclasses.fields(py)) == arity, f"{con}: arity {arity} in Haskell"
        if base is not None:
            assert issubclass(py, base), f"{con} must subclass {base.__name__}"


# ---------------------------------------------------------------------------
# Exports: present or excluded with a reason
# ---------------------------------------------------------------------------

#: Haskell export -> Python name, where the Python name is not the snake_case.
ALIASES = {
    "ConsensusConfig": "PraosConfig",
    "Ticked": "TickedPraosState",
}

#: Haskell exports not mirrored, with the reason.
EXCLUDED_EXPORTS = {
    "PraosCrypto": "a crypto class; vibe has the one StandardCrypto instance",
    "HasMaxMajorProtVer": "a class; the Praos instance is praos.proto_max_major_pv",
    "PraosProtocolSupportsNode": (
        "a class; the Praos instance is praos.get_praos_nonces and praos.get_op_cert_counters"
    ),
    "KESEvolution": "a type synonym for Relative.Period: an int",
    "mkDynamicHotKey": "takes a KeyProducer, i.e. the KES agent, which is NEW (plan §7.2)",
}

EXPORT_MODULES = [
    (PRAOS_HS, praos),
    (VIEWS_HS, praos),
    (COMMON_HS, praos_common),
    (HOTKEY_HS, hotkey),
    (FORECAST_HS, forecast),
]


def _py_name(hs: str) -> str:
    if hs in ALIASES:
        return ALIASES[hs]
    return hs if hs[0].isupper() else _snake(hs)


@pytest.mark.parametrize(
    ("path", "module"), EXPORT_MODULES, ids=[p.name for p, _ in EXPORT_MODULES]
)
def test_exports_are_mirrored(path: Path, module: ModuleType) -> None:
    missing = sorted(
        hs for hs in _exports(path) - EXCLUDED_EXPORTS.keys() if not hasattr(module, _py_name(hs))
    )
    assert not missing, f"Haskell exports with no Python counterpart: {missing}"


# ---------------------------------------------------------------------------
# Docstrings: every public symbol cites its Haskell source, and the citation is right
# ---------------------------------------------------------------------------

_CITE = re.compile(r"\b([A-Z]{1,3}):(\d+)(?:-(\d+))?\b")
_ALIAS = re.compile(r"``([A-Z]{1,3})`` =\s*(vendor/\S+?\.hs)")
_NOT_NAMES = {
    "instance", "data", "newtype", "type", "class", "where", "of", "Just", "Nothing",
    "Maybe", "Either", "Except", "Word16", "Word32", "Word64", "Int", "Natural",
    "Integer", "Rational", "Map", "SlotNo", "BlockNo", "WithOrigin", "Version",
    "Praos", "blk", "proto", "era",
}  # fmt: skip


def _docstrings(module: ModuleType) -> dict[str, str]:
    """Docstring of every public top-level symbol and method, including the
    string after a ``type`` alias or constant.
    """
    tree = ast.parse(inspect.getsource(module))
    public = set(module.__all__)
    out: dict[str, str] = {}
    body = tree.body
    for i, node in enumerate(body):
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in public:
            out[node.name] = ast.get_docstring(node) or ""
            if isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, ast.FunctionDef) and not sub.name.startswith("_"):
                        out[f"{node.name}.{sub.name}"] = ast.get_docstring(sub) or ""
        elif isinstance(node, (ast.TypeAlias, ast.Assign)):
            target = node.name if isinstance(node, ast.TypeAlias) else node.targets[0]
            name = getattr(target, "id", None)
            if name in public:
                nxt = body[i + 1] if i + 1 < len(body) else None
                is_doc = isinstance(nxt, ast.Expr) and isinstance(nxt.value, ast.Constant)
                out[name] = nxt.value.value if is_doc else ""
    return out


def _aliases(module: ModuleType) -> dict[str, Path]:
    return {k: ROOT / v for k, v in _ALIAS.findall(module.__doc__ or "")}


def _quoted_names(doc: str) -> set[str]:
    names: set[str] = set()
    for lit in re.findall(r"``(.+?)``", doc, flags=re.S):
        names.update(re.findall(r"[A-Za-z_][\w']*", lit))
    return {n for n in names if len(n) > 2} - _NOT_NAMES


@pytest.mark.parametrize("module", CONTRACTS, ids=[m.__name__.split(".")[-1] for m in CONTRACTS])
def test_every_symbol_cites_its_haskell_source(module: ModuleType) -> None:
    aliases = _aliases(module)
    docs = _docstrings(module)
    assert set(module.__all__) <= docs.keys(), set(module.__all__) - docs.keys()
    problems: list[str] = []
    for name, doc in docs.items():
        cites = [c for c in _CITE.findall(doc) if c[0] in aliases]
        vendor_cites = re.findall(r"(vendor/\S+?\.hs):(\d+)(?:-(\d+))?", doc)
        if not cites and not vendor_cites:
            problems.append(f"{name}: no Haskell line citation")
            continue
        names = _quoted_names(doc)
        targets = [(aliases[a], lo, hi) for a, lo, hi in cites]
        targets += [(ROOT / p, lo, hi) for p, lo, hi in vendor_cites]
        for path, lo, hi in targets:
            lines = _read(path).splitlines()[int(lo) - 1 : int(hi or lo)]
            text = "\n".join(lines)
            if not any(re.search(rf"\b{re.escape(n)}\b", text) for n in names):
                problems.append(f"{name}: {path.name}:{lo}-{hi} quotes none of {sorted(names)}")
    assert not problems, "\n".join(problems)


def test_contracts_carry_the_marker() -> None:
    for m in CONTRACTS:
        assert isinstance(m.__haskell_api__, str) and m.__haskell_api__


def test_stub_owner_names_are_plan_modules() -> None:
    """Every stub names the plan module, or module part, that fills it in (``m7.3.<k>[a-z]-<slug>``)."""
    for m in CONTRACTS:
        for k, v in vars(m).items():
            if k.startswith("_") and k.isupper() and isinstance(v, str):
                assert re.fullmatch(r"m7\.3\.\d+[a-z]?-[a-z0-9-]+", v), (m.__name__, k, v)


def test_contract_init_reexports_nothing() -> None:
    """The package ``__init__`` files hold a docstring only (rework plan §2.2)."""
    for pkg in ("vibe.cardano.consensus.protocol", "vibe.cardano.consensus.shelley"):
        tree = ast.parse(inspect.getsource(importlib.import_module(pkg)))
        assert [type(n) for n in tree.body] == [ast.Expr], pkg
