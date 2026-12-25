"""The ChainDB/LedgerDB contracts against the Haskell 11.2.4 sources (plan module 6.1).

Every check reads the vendored Haskell (ouroboros-consensus 5.5.0.0,
ouroboros-network 2.1.1.0 at the pins of ``vendor/pins.toml``) and compares
the Python contract with it:

* **records, field by field**: each Haskell record field is a member of the
  Python Protocol or dataclass (``camelCase`` → ``snake_case``) and nothing
  else is; the fakes implement every member. Excluded fields are listed with
  the reason (Peras, plan §7.2);
* **effects**: in the ChainDB records a field of type ``m a`` is an ``async``
  method; the LedgerDB records (``LedgerDB``, ``TestInternals``, ``InitDB``,
  the forkers and ``LedgerTablesHandle``), and the ChainDB fields that only
  delegate to the LedgerDB, are synchronous and thread-safe (decision C2,
  2026-12-22), so their ``m a`` fields are plain methods; an ``STM m a`` read
  is a plain method and a pure field is a property;
* **sum types, constructor by constructor**;
* **citations**: every ``Haskell: ``Sym`` (vendor/…hs:a-b)`` citation in the
  contract modules names a file that exists, a valid line range and a symbol
  that occurs in that range; every public symbol carries one.

A missing vendor checkout is an error, not a skip: run
``git submodule update --init vendor/ouroboros-consensus vendor/ouroboros-network``.
"""

from __future__ import annotations

import ast
import dataclasses
import enum
import inspect
import re
import typing
from pathlib import Path

import pytest

from vibe.cardano.storage.chain_db import api as chain_db_api
from vibe.cardano.storage.chain_db import chain_diff, follower, iterator
from vibe.cardano.storage.ledger_db import api as ledger_db_api
from vibe.cardano.testing.fakes import chain_db as fake_chain_db
from vibe.cardano.testing.fakes import ledger_db as fake_ledger_db

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
CS = "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"
CHAINDB_API = f"{CS}/Storage/ChainDB/API.hs"
PUNISH = f"{CS}/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs"
LEDGERDB_API = f"{CS}/Storage/LedgerDB/API.hs"
FORKER = f"{CS}/Storage/LedgerDB/Forker.hs"
LEDGER_SEQ = f"{CS}/Storage/LedgerDB/V2/LedgerSeq.hs"
SNAPSHOTS = f"{CS}/Storage/LedgerDB/Snapshots.hs"
DIFF = f"{CS}/Fragment/Diff.hs"
TABLES_DIFF = f"{CS}/Ledger/Tables/Diff.hs"
LSQ_TYPE = "vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Type.hs"

CONTRACT_MODULES = [chain_db_api, follower, iterator, chain_diff, ledger_db_api]

# ChainDB fields that are NEW in vibe (Peras, plan §2.2 and §7.2): absent on purpose.
PERAS_FIELDS = {
    "getPerasWeightSnapshot",
    "getLatestPerasCertSeen",
    "getLatestPerasCertOnChainRound",
    "addPerasCertAsync",
    "getPerasCertsAfter",
    "getPerasCertIds",
    "addPerasVoteWithAsyncCertHandling",
    "getPerasVotesAfter",
    "getPerasVoteIds",
    "getPerasEpochContextResolverHandle",
    "getPerasVotingViewHandle",
    "getPerasCertInclusionViewHandle",
    "getTimeResolutionContextHandle",
}

# STM fields that wait (``retry``) rather than read: async in Python.
STM_WAITS = {"blockWrittenToDisk", "blockProcessed"}

# Decision C2 (2026-12-22): the LedgerDB is synchronous and thread-safe, so an
# ``m a`` field of these records is a plain method; async callers use
# ``asyncio.to_thread`` at their edge.
SYNC_RECORDS = {
    "LedgerDB",
    "TestInternals",
    "InitDB",
    "Forker",
    "ReadOnlyForker",
    "LedgerTablesHandle",
}
# ChainDB fields that only open or read LedgerDB forkers: synchronous for the same reason.
SYNC_CHAINDB_FIELDS = {
    "allocInRegistryReadOnlyForkerAtPoint",
    "openReadOnlyForkerAtPoint",
    "getStatistics",
}


def _haskell(rel: str) -> str:
    path = ROOT / rel
    assert path.is_file(), (
        f"{rel} is missing: run `git submodule update --init vendor/ouroboros-consensus "
        "vendor/ouroboros-network` (see packages/vibe-cardano/CONVENTIONS.md)"
    )
    return path.read_text()


def _strip_comments(src: str) -> str:
    src = re.sub(r"\{-.*?-\}", "", src, flags=re.S)
    return re.sub(r"--.*$", "", src, flags=re.M)


def _decl(src: str, name: str) -> str:
    """The text of the top-level ``data``/``newtype`` declaration of ``name``."""
    lines = src.splitlines()
    pat = re.compile(rf"^(data|newtype) {re.escape(name)}\b")
    for i, line in enumerate(lines):
        if pat.match(line):
            out = [line]
            for nxt in lines[i + 1 :]:
                if nxt and not nxt[0].isspace():
                    break
                out.append(nxt)
            return "\n".join(out)
    raise AssertionError(f"no data/newtype {name} in Haskell source")


def _split_top(text: str, sep: str) -> list[str]:
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def haskell_record(rel: str, name: str) -> dict[str, str]:
    """Field name → field type of the Haskell record ``name``, in source order."""
    decl = _strip_comments(_decl(_haskell(rel), name))
    body = decl[decl.index("{") + 1 :]
    depth, end = 1, 0
    for end, ch in enumerate(body):
        depth += ch in "([{"
        depth -= ch in ")]}"
        if depth == 0:
            break
    fields: dict[str, str] = {}
    for seg in _split_top(body[:end], ","):
        m = re.match(r"\s*([a-z][A-Za-z0-9_']*)\s*::(.*)", seg, flags=re.S)
        assert m, f"cannot parse field {seg!r} of {name}"
        fields[m.group(1)] = " ".join(m.group(2).split())
    return fields


def haskell_constructors(rel: str, name: str) -> list[str]:
    """Constructor names of the Haskell sum type ``name``."""
    decl = _strip_comments(_decl(_haskell(rel), name))
    decl = re.split(r"\bderiving\b", decl)[0]
    rhs = decl.split("=", 1)[1]
    return [re.match(r"\s*!?\(?([A-Z]\w*)", alt).group(1) for alt in _split_top(rhs, "|")]


def snake(name: str) -> str:
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    s = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", s)
    return s.lower()


def python_members(cls: type) -> set[str]:
    if dataclasses.is_dataclass(cls):
        return {f.name for f in dataclasses.fields(cls)}
    return {
        n
        for n, v in vars(cls).items()
        if not n.startswith("_") and (callable(v) or isinstance(v, property))
    }


# (Haskell file, record, contract class, fakes that must implement it, excluded fields)
RECORDS = [
    (CHAINDB_API, "ChainDB", chain_db_api.ChainDB, [fake_chain_db.FakeChainDB], PERAS_FIELDS),
    (CHAINDB_API, "AddBlockPromise", chain_db_api.AddBlockPromise, [], set()),
    (CHAINDB_API, "ChainSelectionPromise", chain_db_api.ChainSelectionPromise, [], set()),
    (CHAINDB_API, "WithPoint", chain_db_api.WithPoint, [], set()),
    (CHAINDB_API, "Iterator", iterator.Iterator, [], set()),
    (CHAINDB_API, "Follower", follower.Follower, [fake_chain_db.FakeFollower], set()),
    (PUNISH, "InvalidBlockPunishment", chain_db_api.InvalidBlockPunishment, [], set()),
    (DIFF, "ChainDiff", chain_diff.ChainDiff, [], set()),
    (LEDGERDB_API, "LedgerDB", ledger_db_api.LedgerDB, [fake_ledger_db.FakeLedgerDB], set()),
    (LEDGERDB_API, "TestInternals", ledger_db_api.TestInternals, [], set()),
    (LEDGERDB_API, "InitDB", ledger_db_api.InitDB, [], set()),
    (LEDGERDB_API, "LedgerDbCfgF", ledger_db_api.LedgerDbCfg, [], set()),
    (FORKER, "Forker", ledger_db_api.Forker, [fake_ledger_db.FakeForker], set()),
    (FORKER, "ReadOnlyForker", ledger_db_api.ReadOnlyForker, [fake_ledger_db.FakeForker], set()),
    (FORKER, "RangeQuery", ledger_db_api.RangeQuery, [], set()),
    (FORKER, "Statistics", ledger_db_api.Statistics, [], set()),
    (FORKER, "ExceededRollback", ledger_db_api.ExceededRollback, [], set()),
    (FORKER, "ValidateArgs", ledger_db_api.ValidateArgs, [], set()),
    (FORKER, "AnnLedgerError", ledger_db_api.AnnLedgerError, [], set()),
    (LEDGER_SEQ, "LedgerTablesHandle", ledger_db_api.LedgerTablesHandle, [], set()),
    (LEDGER_SEQ, "StateRef", ledger_db_api.StateRef, [], set()),
    (SNAPSHOTS, "DiskSnapshot", ledger_db_api.DiskSnapshot, [], set()),
]


def test_record_fields_match_haskell():
    problems = []
    for rel, name, cls, fakes, excluded in RECORDS:
        fields = haskell_record(rel, name)
        if not excluded <= set(fields):
            problems.append(f"excluded fields not in Haskell {name}: {excluded - set(fields)}")
        expected = {snake(f) for f in fields if f not in excluded}
        got = python_members(cls)
        if got != expected:
            problems.append(
                f"{cls.__name__} vs Haskell {name}: missing {sorted(expected - got)}, "
                f"extra {sorted(got - expected)}"
            )
        for fake in fakes:
            if missing := sorted(m for m in expected if not hasattr(fake, m)):
                problems.append(f"{fake.__name__} lacks {missing} of Haskell {name}")
    assert not problems, "\n".join(problems)


def test_chain_db_record_order_matches_haskell():
    """Members appear in Haskell's field order, so reviewers can read them side by side."""
    fields = [snake(f) for f in haskell_record(CHAINDB_API, "ChainDB") if f not in PERAS_FIELDS]
    assert [n for n in vars(chain_db_api.ChainDB) if n in set(fields)] == fields


def _unwrap(htype: str) -> str:
    """Drop a strictness bang and parentheses that enclose the whole type."""
    htype = htype.strip().lstrip("!").strip()
    while htype.startswith("("):
        depth = 0
        for i, ch in enumerate(htype):
            depth += ch in "([{"
            depth -= ch in ")]}"
            if depth == 0:
                break
        if i != len(htype) - 1:
            break
        htype = htype[1:-1].strip()
    return htype


def _arrows(htype: str) -> list[str]:
    """Split a Haskell type on its top-level ``->``: arguments, then the result."""
    htype = re.sub(r"^forall [^.]*\.\s*", "", _unwrap(htype))
    htype = re.sub(r"^\w+ ~ \w+ =>\s*", "", htype)
    parts, depth, cur, i = [], 0, "", 0
    while i < len(htype):
        ch = htype[i]
        depth += ch in "([{"
        depth -= ch in ")]}"
        if depth == 0 and htype.startswith("->", i):
            parts.append(cur)
            cur, i = "", i + 2
            continue
        cur += ch
        i += 1
    parts.append(cur)
    return [_unwrap(p) for p in parts]


PROTOCOLS = [r for r in RECORDS if not dataclasses.is_dataclass(r[2])]


def test_effects_follow_haskell_types():
    problems = []
    for rel, name, cls, _fakes, excluded in PROTOCOLS:
        problems += _effect_problems(rel, name, cls, excluded)
    assert not problems, "\n".join(problems)


def _effect_problems(rel, name, cls, excluded) -> list[str]:
    problems = []
    for field, htype in haskell_record(rel, name).items():
        if field in excluded:
            continue
        member = vars(cls).get(snake(field))
        if member is None:
            continue  # reported by test_record_fields_match_haskell
        *args, result = _arrows(htype)
        if isinstance(member, property):
            kind = "property"
        elif inspect.iscoroutinefunction(member):
            kind = "async"
        else:
            kind = "sync"
        sync_storage = name in SYNC_RECORDS or (name == "ChainDB" and field in SYNC_CHAINDB_FIELDS)
        if field in STM_WAITS or result.split()[0] == "m":
            want = {"sync"} if sync_storage else {"async"}
        elif result.startswith("STM m"):
            want = {"sync"}
        elif result.startswith("WithEarlyExit m"):
            want = {"sync"}  # continuation bracket → context manager
        elif args:
            want = {"sync"}  # a pure function field
        else:
            want = {"property"}
        if kind not in want:
            problems.append(f"{name}.{field} :: {htype} should be {want}, is {kind}")
    return problems


def _py_constructors(obj) -> list[str]:
    if isinstance(obj, type) and issubclass(obj, enum.Enum):
        return [m.name for m in obj]
    if isinstance(obj, typing.TypeAliasType):
        return [
            typing.get_origin(a).__name__ if typing.get_origin(a) else a.__name__
            for a in typing.get_args(obj.__value__)
        ]
    # exception hierarchy: direct subclasses, in definition order
    return [c.__name__ for c in obj.__subclasses__()]


SUMS = [
    (CHAINDB_API, "AddBlockResult", chain_db_api.AddBlockResult, {}),
    (CHAINDB_API, "IteratorResult", None, {}),
    (CHAINDB_API, "UnknownRange", iterator.UnknownRange, {}),
    (CHAINDB_API, "ChainType", follower.ChainType, {}),
    (CHAINDB_API, "ChainDbFailure", chain_db_api.ChainDbFailure, {}),
    (CHAINDB_API, "ChainDbError", chain_db_api.ChainDbError, {}),
    (PUNISH, "Invalidity", chain_db_api.Invalidity, {}),
    (FORKER, "GetForkerError", ledger_db_api.GetForkerError, {}),
    (FORKER, "ValidateResult", ledger_db_api.ValidateResult, {}),
    (FORKER, "RangeQueryPrevious", ledger_db_api.RangeQueryPrevious, {}),
    (FORKER, "TraceValidateEvent", None, {}),
    (LEDGERDB_API, "InitLog", ledger_db_api.InitLog, {}),
    (LEDGERDB_API, "LedgerDbPrune", ledger_db_api.LedgerDbPrune, {}),
    (LEDGERDB_API, "WhereToTakeSnapshot", ledger_db_api.WhereToTakeSnapshot, {}),
    (
        LEDGERDB_API,
        "LedgerDbError",
        ledger_db_api.LedgerDbError,
        {"ClosedDBError": "LedgerDbClosedDBError"},
    ),
    (SNAPSHOTS, "SnapshotFailure", ledger_db_api.SnapshotFailure, {}),
    (SNAPSHOTS, "ReadSnapshotErr", ledger_db_api.ReadSnapshotErr, {}),
    (SNAPSHOTS, "MetadataErr", ledger_db_api.MetadataErr, {}),
    (TABLES_DIFF, "Delta", ledger_db_api.Delta, {}),
    (LSQ_TYPE, "Target", ledger_db_api.Target, {}),
]


def test_sum_constructors_match_haskell():
    problems = []
    for rel, name, obj, renamed in SUMS:
        want = [renamed.get(c, c) for c in haskell_constructors(rel, name)]
        if obj is None:  # spelled as an inline union: each constructor class must exist
            module = iterator if name == "IteratorResult" else ledger_db_api
            got = [c for c in want if isinstance(getattr(module, c, None), type)]
        else:
            got = _py_constructors(obj)
        if got != want:
            problems.append(f"{name}: Haskell {want}, Python {got}")
    assert not problems, "\n".join(problems)


# --- Module exports ------------------------------------------------------------

# Haskell exports that have no Python symbol in these contracts, with the reason.
# Everything else a mirrored Haskell module exports must be defined here.
_PERAS = "Peras is NEW (plan §7.2)"
_SYNONYM = "type synonym specialised to ExtLedgerState: Python writes the generic form"
EXPORT_EXCLUSIONS = {
    # ChainDB.API
    **dict.fromkeys(
        [
            "AddPerasCertChainSelOutcome",
            "AddPerasCertPromise",
            "AddPerasCertResult",
            "AddPerasVoteResult",
            "addPerasCertSync",
            "addPerasVoteSync",
            "WithBoostedBlockStatus",
            "forgetBoostedBlockStatus",
            "PerasVotingViewError",
            "PerasVotingViewHandle",
            "isPerasVotingAllowedWithHandle",
            "PerasCertInclusionViewError",
            "PerasCertInclusionViewHandle",
            "needCertWithHandle",
        ],
        _PERAS,
    ),
    "GetLoEFragment": "Genesis LoE is NEW (plan §7.2)",
    "LoE": "Genesis LoE is NEW (plan §7.2)",
    "BlockComponent": "re-export of Storage.Common, owned by m7.2.0",
    "StreamFrom": "re-export of Storage.Common, owned by m7.2.0",
    "StreamTo": "re-export of Storage.Common, owned by m7.2.0",
    "validBounds": "re-export of Storage.Common, owned by m7.2.0",
    "SeekBlockError": "re-export of ImmutableDB.API, owned by m7.2.0",
    "IsEBB": "re-export of Ouroboros.Consensus.Block.EBB (consumed block type)",
    # LedgerDB.API
    "LedgerDB'": _SYNONYM,
    "TestInternals'": _SYNONYM,
    "LedgerDbSerialiseConstraints": "constraint synonym, no runtime value",
    "CanUpgradeLedgerTables": "V2 in-memory backend class; not ported, values are stored as written and decoded per read state (gaps/storage.md)",
    "ReplayGoal": "replay tracing, plan module 6.4",
    "ReplayStart": "replay tracing, plan module 6.4",
    "TraceReplayEvent": "replay tracing, plan module 6.4",
    "TraceReplayProgressEvent": "replay tracing, plan module 6.4",
    "TraceReplayStartEvent": "replay tracing, plan module 6.4",
    "decorateReplayTracerWithGoal": "replay tracing, plan module 6.4",
    "decorateReplayTracerWithStart": "replay tracing, plan module 6.4",
    "StreamingBackend": "snapshot-converter streaming, not used by the node",
    "Yield": "snapshot-converter streaming, not used by the node",
    "Sink": "snapshot-converter streaming, not used by the node",
    "Decoders": "snapshot-converter streaming, not used by the node",
    # LedgerDB.Forker
    "Forker'": _SYNONYM,
    "ReadOnlyForker'": _SYNONYM,
    "AnnLedgerError'": _SYNONYM,
    "ForkerKey": "V2 forker bookkeeping, in vibe.cardano.storage.ledger_db.forker (6.3)",
    "TraceForkerEvent": "forker tracing, in vibe.cardano.storage.ledger_db.forker (6.3)",
    "TraceForkerEventWithKey": "forker tracing, in vibe.cardano.storage.ledger_db.forker (6.3)",
    "ForkerWasCommitted": "forker tracing, in vibe.cardano.storage.ledger_db.forker (6.3)",
    "PushStart": "newtype over RealPoint, flattened into StartedPushingBlockToTheLedgerDb",
    "PushGoal": "newtype over RealPoint, flattened into StartedPushingBlockToTheLedgerDb",
    "Pushing": "newtype over RealPoint, flattened into StartedPushingBlockToTheLedgerDb",
}
EXPORT_RENAMES = {"LedgerDbCfgF": "LedgerDbCfg"}
MIRRORED_MODULES = [CHAINDB_API, DIFF, LEDGERDB_API, FORKER]


def haskell_exports(rel: str) -> list[str]:
    """Names in the export list of a Haskell module (``Foo (..)`` → ``Foo``)."""
    src = _strip_comments(_haskell(rel))
    m = re.search(r"^module\s+[\w.]+\s*\((.*?)\)\s*where", src, flags=re.S | re.M)
    assert m, f"no export list in {rel}"
    names = []
    for item in _split_top(m.group(1), ","):
        item = re.sub(r"\(.*\)", "", item).strip()
        if item and not item.startswith("module "):
            names.append(item.split(".")[-1] if item[0].isupper() else item.rsplit(".", 1)[-1])
    return names


def test_haskell_exports_are_in_the_contracts():
    """Every function and type the mirrored Haskell modules export exists, or is excluded."""
    python = set().union(*(set(m.__all__) for m in CONTRACT_MODULES))
    problems, exported = [], set()
    for rel in MIRRORED_MODULES:
        for name in haskell_exports(rel):
            exported.add(name)
            if name in EXPORT_EXCLUSIONS:
                continue
            want = EXPORT_RENAMES.get(name, name if name[0].isupper() else snake(name))
            if want not in python:
                problems.append(
                    f"{rel.rsplit('/', 1)[-1]} exports {name}: no {want} in the contracts"
                )
    problems += [
        f"excluded {n} is not exported by Haskell" for n in EXPORT_EXCLUSIONS.keys() - exported
    ]
    assert not problems, "\n".join(problems)


# --- Citations -----------------------------------------------------------------

CITE = re.compile(
    r"Haskell: ``(?P<sym>[A-Za-z0-9_.']+)``[^(]*\((?P<path>vendor/\S+?\.hs):(?P<a>\d+)(?:-(?P<b>\d+))?\)"
)


def _docstrings(module) -> list[tuple[str, str]]:
    """(owner, docstring) for the module, classes, functions and documented type aliases."""
    tree = ast.parse(Path(module.__file__).read_text())
    out = [("<module>", ast.get_docstring(tree) or "")]
    body = tree.body
    for i, node in enumerate(body):
        if isinstance(node, ast.TypeAlias):
            nxt = body[i + 1] if i + 1 < len(body) else None
            doc = (
                nxt.value.value
                if isinstance(nxt, ast.Expr) and isinstance(nxt.value, ast.Constant)
                else ""
            )
            out.append((node.name.id, doc))
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((node.name, ast.get_docstring(node) or ""))
            if isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        if not sub.name.startswith("_"):
                            out.append((f"{node.name}.{sub.name}", ast.get_docstring(sub) or ""))
    return out


def test_citations_resolve_in_haskell():
    problems, seen = [], 0
    for module in CONTRACT_MODULES:
        for owner, doc in _docstrings(module):
            for m in CITE.finditer(" ".join(doc.split())):
                lines = _haskell(m["path"]).splitlines()
                a, b = int(m["a"]), int(m["b"] or m["a"])
                ident = m["sym"].split(".")[-1]
                window = "\n".join(lines[a - 1 : b])
                if not 1 <= a <= b <= len(lines):
                    problems.append(f"{module.__name__}.{owner}: bad range {a}-{b}")
                elif not re.search(rf"\b{re.escape(ident)}\b", window):
                    problems.append(
                        f"{module.__name__}.{owner}: {ident} not at {m['path']}:{a}-{b}"
                    )
                seen += 1
    assert not problems, "\n".join(problems)
    assert seen > 150


def test_every_public_symbol_cites_haskell():
    problems = []
    for module in CONTRACT_MODULES:
        docs = dict(_docstrings(module))
        public = set(module.__all__)
        problems += [
            f"{module.__name__}.{owner}: no Haskell citation"
            for owner, doc in docs.items()
            if owner.split(".")[0] in public and not CITE.search(" ".join(doc.split()))
        ]
        problems += [
            f"{module.__name__}.{name}: in __all__ but not defined here"
            for name in sorted(public - set(docs))
            if not (module is chain_db_api and name == "ChainType")  # re-exported from follower
        ]
    assert not problems, "\n".join(problems)


def test_contracts_carry_the_haskell_module_marker():
    want = {
        chain_db_api: "Ouroboros.Consensus.Storage.ChainDB.API",
        follower: "Ouroboros.Consensus.Storage.ChainDB.API",
        iterator: "Ouroboros.Consensus.Storage.ChainDB.API",
        chain_diff: "Ouroboros.Consensus.Fragment.Diff",
        ledger_db_api: "Ouroboros.Consensus.Storage.LedgerDB.API",
    }
    for module, haskell_module in want.items():
        assert module.__haskell_api__ == haskell_module
        src = _haskell(
            {
                "Ouroboros.Consensus.Storage.ChainDB.API": CHAINDB_API,
                "Ouroboros.Consensus.Fragment.Diff": DIFF,
                "Ouroboros.Consensus.Storage.LedgerDB.API": LEDGERDB_API,
            }[haskell_module]
        )
        assert re.search(rf"^module {re.escape(haskell_module)}\b", src, flags=re.M)
