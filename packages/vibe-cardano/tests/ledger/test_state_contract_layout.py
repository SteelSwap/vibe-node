"""Golden: the m7.4.0b state contracts match the vendored Haskell declarations.

Each frozen record in the ledger-state, governance-state, transition, forecast and
state-query contracts cites the Haskell constructor it mirrors (``vendor/...hs:A-B``
in its docstring). This test parses the vendored Haskell source at the 11.2.4 pin and
checks, for every such record:

* the cited file declares a constructor of the same name inside the cited line range;
* record constructors: the Python fields are the Haskell field names, snake_cased,
  in the same order (field order is the CBOR order for every ``Rec``/``RecD`` codec);
* positional constructors: the same number of fields.

Sum types (PEP 695 ``type`` unions) and enums are checked against the Haskell
constructor order, which fixes their CBOR tags. The oracle is the vendored Haskell
source itself, so a re-pin that reorders a field fails here.
"""

from __future__ import annotations

import dataclasses
import enum
import importlib
import inspect
import re
import typing
from pathlib import Path

import pytest

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]

CONTRACT_MODULES = [
    "vibe.cardano.ledger.core.state.account",
    "vibe.cardano.ledger.core.state.cert_state",
    "vibe.cardano.ledger.core.state.chain_account",
    "vibe.cardano.ledger.core.state.governance",
    "vibe.cardano.ledger.core.state.leios_committee",
    "vibe.cardano.ledger.core.state.pool_distr",
    "vibe.cardano.ledger.core.state.snapshots",
    "vibe.cardano.ledger.core.state.stake",
    "vibe.cardano.ledger.core.state.stake_pool",
    "vibe.cardano.ledger.core.state.utxo",
    "vibe.cardano.ledger.eras.shelley.ledger_state",
    "vibe.cardano.ledger.eras.conway.governance.state",
    "vibe.cardano.ledger.eras.conway.governance.proposals",
    "vibe.cardano.ledger.eras.conway.governance.enact",
    "vibe.cardano.ledger.eras.shelley.transition",
    "vibe.cardano.ledger.eras.conway.transition",
    "vibe.cardano.ledger.eras.shelley.api.forecast",
    "vibe.cardano.ledger.api.state_query",
]

# Records whose Haskell definition is in cardano-crypto-leios, not cardano-ledger:
# ``LeiosSeat`` and ``LeiosCommittee`` come from cardano-crypto-leios 0.3.0.0
# (re-exported by Cardano.Ledger.State.LeiosCommittee). vendor/cardano-base ships 0.2.0.0,
# so they are checked against the second checkout at the 0.3.0.0 pin (vendor/pins.toml).
LEIOS_RECORDS = {"LeiosSeat", "LeiosCommittee"}
LEIOS_SOURCE = (
    REPO / "vendor" / "cardano-base-leios" / "cardano-crypto-leios/src/Cardano/Crypto/Leios.hs"
)
# Haskell constructor names that differ from the Python class name.
CTOR_OVERRIDES = {"LeiosCommittee": "UnsafeLeiosCommittee"}

# Python names that do not follow the mechanical snake_case of the Haskell name.
FIELD_OVERRIDES: dict[str, str] = {}

# (module, union alias, Haskell file, Haskell type) for every sum type.
_SQ = "vibe.cardano.ledger.api.state_query"
_GOV_Q = "libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query/Governance.hs"
_CORE = "libs/cardano-ledger-core/src/Cardano/Ledger/State/"
SUMS = [
    (
        "vibe.cardano.ledger.core.state.stake_pool",
        "StakePoolRelay",
        _CORE + "StakePool.hs",
        "StakePoolRelay",
    ),
    (
        "vibe.cardano.ledger.core.state.cert_state",
        "CommitteeAuthorization",
        _CORE + "CertState.hs",
        "CommitteeAuthorization",
    ),
    (
        "vibe.cardano.ledger.core.state.governance",
        "FuturePParams",
        _CORE + "Governance.hs",
        "FuturePParams",
    ),
    (_SQ, "HotCredAuthStatus", _GOV_Q, "HotCredAuthStatus"),
    (_SQ, "NextEpochChange", _GOV_Q, "NextEpochChange"),
]

ENUMS = [
    (
        "vibe.cardano.ledger.eras.conway.governance.state",
        "DefaultVote",
        "eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs",
        "DefaultVote",
    ),
    (_SQ, "MemberStatus", _GOV_Q, "MemberStatus"),
    (_SQ, "NextEpochChangeTag", _GOV_Q, "NextEpochChange"),
    (
        "vibe.cardano.ledger.eras.shelley.api.forecast",
        "Timeline",
        "eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Forecast.hs",
        "Timeline",
    ),
]

_CITATION = re.compile(r"\(?(vendor/cardano-ledger/[\w/.\-]+\.hs):(\d+)-(\d+)")
_LEIOS_CITATION = re.compile(
    r"vendor/cardano-base-leios/cardano-crypto-leios/src/Cardano/Crypto/Leios\.hs:(\d+)(?:-(\d+))?"
)


def _ledger(rel: str) -> Path:
    return REPO / "vendor" / "cardano-ledger" / rel


def _require(path: Path) -> list[str]:
    if not path.is_file():
        pytest.skip(f"vendor/cardano-ledger submodule not checked out ({path.name})")
    return path.read_text().split("\n")


def _leios_source() -> list[str]:
    """Cardano.Crypto.Leios at the pinned cardano-crypto-leios 0.3.0.0 commit."""
    if not LEIOS_SOURCE.is_file():
        pytest.fail(
            "vendor/cardano-base-leios is not checked out; run "
            "`git submodule update --init vendor/cardano-base-leios` (missing oracle data is an error)"
        )
    return LEIOS_SOURCE.read_text().split("\n")


def _strip_comment(line: str) -> str:
    return line.split("--", 1)[0]


def snake(name: str) -> str:
    """Haskell field name to the Python field name the contracts use."""
    if name in FIELD_OVERRIDES:
        return FIELD_OVERRIDES[name]
    for acronym, word in (
        ("UTxO", "Utxo"),
        ("DRep", "Drep"),
        ("PParams", "Pparams"),
        ("PParam", "Pparam"),
        ("VKey", "Vkey"),
    ):
        name = name.replace(acronym, word)
    if name.startswith("iR"):
        name = "ir" + name[2:]
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def _constructor(lines: list[str], ctor: str) -> tuple[int, str]:
    """Line number (1-based) and declaration text of constructor ``ctor``."""
    code = [_strip_comment(raw).rstrip() for raw in lines]
    after_eq = re.compile(rf"[=|]\s*{re.escape(ctor)}\b")
    for i, line in enumerate(code):
        stripped = line.strip()
        if "::" in line.split(ctor, 1)[0] or not re.search(rf"\b{re.escape(ctor)}\b", line):
            continue
        prev = next((c.strip() for c in reversed(code[:i]) if c.strip()), "")
        decl = next((c for c in reversed(code[:i]) if c and not c[0].isspace()), "")
        if (
            stripped.startswith(ctor)
            and prev.endswith(("=", "|"))
            and decl.startswith(("data ", "newtype ", "type data "))
        ):
            start = line.index(ctor)
        elif stripped.startswith(("data ", "newtype ", "=", "|")) and after_eq.search(line):
            start = after_eq.search(line).end() - len(ctor)
        else:
            continue
        text = line[start + len(ctor) :]
        depth = text.count("{") - text.count("}")
        j = i + 1
        while j < len(lines):
            nxt, s = code[j], code[j].strip()
            if lines[j].strip().startswith("--"):
                j += 1
                continue
            if depth <= 0 and (s.startswith(("|", "deriving")) or not lines[j].strip()):
                break
            text += " " + nxt
            depth += nxt.count("{") - nxt.count("}")
            j += 1
        return i + 1, text
    raise AssertionError(f"constructor {ctor} not found")


def _record_fields(text: str) -> list[str] | None:
    body = text.strip()
    if not body.startswith("{"):
        return None
    inner = body[1 : body.rindex("}")]
    fields: list[str] = []
    depth = 0
    chunk = ""
    for ch in inner:
        depth += ch in "([{"
        depth -= ch in ")]}"
        if ch == "," and depth == 0:
            fields.append(chunk)
            chunk = ""
        else:
            chunk += ch
    fields.append(chunk)
    names: list[str] = []
    for f in fields:
        lhs = f.split("::", 1)[0]
        names.extend(n.strip() for n in lhs.split(","))
    return names


def _positional_arity(text: str) -> int:
    depth = 0
    atoms = 0
    in_atom = False
    for ch in text.replace("!", " ").strip():
        if depth == 0 and ch.isspace():
            in_atom = False
            continue
        if depth == 0 and not in_atom:
            atoms += 1
            in_atom = True
        depth += ch in "(["
        depth -= ch in ")]"
    return atoms


def _sum_constructors(lines: list[str], type_name: str) -> list[str]:
    start = next(
        i
        for i, raw in enumerate(lines)
        if re.match(rf"^\s*(type\s+)?data\s+{re.escape(type_name)}\b", _strip_comment(raw))
    )
    text = ""
    for raw in lines[start:]:
        line = _strip_comment(raw)
        if line.strip().startswith("deriving") or (text and not raw.strip()):
            break
        text += " " + line
    body = text.split("=", 1)[1]
    ctors: list[str] = []
    depth = 0
    chunk = ""
    for ch in body:
        depth += ch in "({["
        depth -= ch in ")}]"
        if ch == "|" and depth == 0:
            ctors.append(chunk)
            chunk = ""
        else:
            chunk += ch
    ctors.append(chunk)
    return [c.split()[0] for c in ctors]


def _records() -> list[tuple[str, type]]:
    found = []
    for name in CONTRACT_MODULES:
        mod = importlib.import_module(name)
        for _, obj in inspect.getmembers(mod, dataclasses.is_dataclass):
            if isinstance(obj, type) and obj.__module__ == name:
                found.append((name, obj))
    return found


RECORDS = _records()


def _union_members() -> set[type]:
    members: set[type] = set()
    for module, alias, _, _ in SUMS:
        members.update(typing.get_args(getattr(importlib.import_module(module), alias).__value__))
    return members


@pytest.mark.parametrize(("module", "cls"), RECORDS, ids=[c.__name__ for _, c in RECORDS])
def test_record_matches_haskell(module: str, cls: type) -> None:
    if cls.__name__ in LEIOS_RECORDS:
        cite = _LEIOS_CITATION.search(cls.__doc__ or "")
        assert cite is not None, f"{cls.__name__} does not cite vendor/cardano-base-leios"
        lo, hi = int(cite.group(1)), int(cite.group(2) or cite.group(1))
        line_no, text = _constructor(
            _leios_source(), CTOR_OVERRIDES.get(cls.__name__, cls.__name__)
        )
        assert lo <= line_no <= hi, (
            f"{cls.__name__} declared at Leios.hs:{line_no}, cited {lo}-{hi}"
        )
        hs_fields = _record_fields(text)
        assert hs_fields is not None, text
        assert [f.name for f in dataclasses.fields(cls)] == [snake(f) for f in hs_fields]
        return
    match = _CITATION.search(cls.__doc__ or "")
    if match is None:
        assert cls in _union_members(), f"{cls.__name__} has no Haskell citation"
        return
    rel, lo, hi = match.group(1), int(match.group(2)), int(match.group(3))
    lines = _require(REPO / rel)
    line_no, text = _constructor(lines, cls.__name__)
    assert lo <= line_no <= hi, f"{cls.__name__} declared at {rel}:{line_no}, cited {lo}-{hi}"
    py_fields = [f.name for f in dataclasses.fields(cls)]
    hs_fields = _record_fields(text)
    if hs_fields is None:
        assert len(py_fields) == _positional_arity(text), (cls.__name__, text)
    else:
        assert py_fields == [snake(f) for f in hs_fields]


@pytest.mark.parametrize(("module", "alias", "rel", "hs_type"), SUMS, ids=[s[1] for s in SUMS])
def test_sum_constructor_order(module: str, alias: str, rel: str, hs_type: str) -> None:
    lines = _require(_ledger(rel))
    union = getattr(importlib.import_module(module), alias)
    members = typing.get_args(union.__value__)
    assert [m.__name__ for m in members] == _sum_constructors(lines, hs_type)
    for member in members:
        _, text = _constructor(lines, member.__name__)
        hs_fields = _record_fields(text)
        py_fields = [f.name for f in dataclasses.fields(member)]
        if hs_fields is None:
            assert len(py_fields) == _positional_arity(text), (member.__name__, text)
        else:
            assert py_fields == [snake(f) for f in hs_fields]


@pytest.mark.parametrize(("module", "name", "rel", "hs_type"), ENUMS, ids=[e[1] for e in ENUMS])
def test_enum_constructor_order(module: str, name: str, rel: str, hs_type: str) -> None:
    lines = _require(_ledger(rel))
    py_enum = getattr(importlib.import_module(module), name)
    assert issubclass(py_enum, enum.Enum)
    hs = [snake(c).upper() for c in _sum_constructors(lines, hs_type)]
    assert [m.name for m in py_enum] == hs
    if issubclass(py_enum, enum.IntEnum):
        assert [m.value for m in py_enum] == list(range(len(hs)))
