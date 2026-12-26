"""The m7.8.0b contracts copy the Haskell records, classes and constructors field by field.

Each check reads the vendored Haskell source at the 11.2.4 pins
(``vendor/ouroboros-consensus`` at ouroboros-consensus 5.5.0.0 and
``vendor/cardano-node`` at 11.2.4) and compares it with the Python contract:

* every record field, in order, is a dataclass field or Protocol member with
  the snake_case name;
* every class method, in order, is a Protocol method;
* except the Leios/Peras members listed in ``NEW_ABSENT``, which are NEW
  (plan §7.2): they must still be in the Haskell source and must not be in
  the Python contract;
* every method of the listed class instances (``HasByteSize``, the tx-measure
  metrics, ``Measure``) is defined on the Python type;
* every sum type's constructors exist with the Haskell name, and enums carry
  the constructor names in order;
* every name a Haskell module exports has a Python counterpart, or is a
  type-level name that Python expresses as a type parameter (listed below);
* ``MEMPOOL_TIMEOUT_DEFAULTS`` equals cardano-node's ``POM.hs`` defaults.

The expected values come only from the Haskell sources, never from vibe.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from pathlib import Path

import pytest

import vibe.core.resource_registry as rr
from vibe.cardano.consensus.ledger import supports_mempool as sm
from vibe.cardano.forge import api as forge_api
from vibe.cardano.mempool import api as mempool_api
from vibe.cardano.node import kernel_api
from vibe.cardano.testing.fakes.mempool import FakeMempool, FakeMempoolSnapshot

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
OC = ROOT / "vendor/ouroboros-consensus"
CONS = OC / "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"
DIFF = OC / "ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus"

API_HS = CONS / "Mempool/API.hs"
CAPACITY_HS = CONS / "Mempool/Capacity.hs"
SUPPORTS_HS = CONS / "Ledger/SupportsMempool.hs"
FORGING_HS = CONS / "Block/Forging.hs"
UTIL_STM_HS = CONS / "Util/STM.hs"
FORGE_HS = DIFF / "NodeKernel/Forge.hs"
NODEKERNEL_HS = DIFF / "NodeKernel.hs"
POM_HS = ROOT / "vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs"


# ---------------------------------------------------------------------------
# A minimal reader for the Haskell declarations we copy
# ---------------------------------------------------------------------------


def _source(path: Path) -> list[str]:
    if not path.is_file():
        pytest.fail(f"{path.relative_to(ROOT)} missing: run `git submodule update --init`")
    return path.read_text().splitlines()


def _snake(name: str) -> str:
    """``removeTxsEvenIfValid`` -> ``remove_txs_even_if_valid``; ``getChainDB`` -> ``get_chain_db``."""
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", s).lower()


def _decl(path: Path, header: str) -> list[str]:
    """Lines of the top-level declaration whose first line matches ``header``."""
    lines = _source(path)
    start = next(i for i, ln in enumerate(lines) if re.match(header, ln))
    body = [lines[start]]
    for ln in lines[start + 1 :]:
        if ln and not ln[0].isspace() and not ln.startswith("--"):
            break
        body.append(ln)
    return body


def record_fields(path: Path, type_name: str) -> list[str]:
    """Field names of ``data T ... = T { f :: ..., ... }`` in order."""
    decl = _decl(path, rf"^(data|newtype) {type_name}\b")
    return [f for ln in decl for f in re.findall(r"(?:^\s*[{,]|\{)\s*(\w+)\s*::", ln)]


def class_methods(path: Path, class_name: str) -> list[str]:
    """Method names of ``class ... => C a where`` in order (associated types excluded)."""
    lines = _source(path)
    head = next(
        i
        for i, ln in enumerate(lines)
        if re.match(rf"^class\b.*\b{class_name} \w+ where\s*$", ln)
        or (re.match(rf"^  {class_name} \w+\s*$", ln) and lines[i + 1].strip() == "where")
    )
    methods = []
    for ln in lines[head + 1 :]:
        if ln and not ln[0].isspace() and not ln.startswith("--"):
            break
        if m := re.match(r"^  (\w+) ::", ln):
            methods.append(m.group(1))
    return methods


def constructors(path: Path, type_name: str) -> list[str]:
    """Constructor names of ``data T = A ... | B ...`` in order."""
    decl = _decl(path, rf"^(type )?data {type_name}\b")
    text = " ".join(ln.split("--")[0] for ln in decl)
    text = text.split(" deriving ")[0]
    return re.findall(r"[=|]\s*([A-Z]\w*)", text)


def exports(path: Path) -> list[str]:
    """Names in the module export list (``T (..)`` gives ``T``)."""
    src = "\n".join(_source(path))
    head = src[src.index("\nmodule ") : src.index(") where")]
    head = re.sub(r"--[^\n]*", "", head)
    return re.findall(r"[(,]\s*([A-Za-z]\w*)", head[head.index("(") :])


def instance_methods(path: Path, class_name: str, type_head: str) -> list[str]:
    """Method names defined by ``instance ... => C (T ...) where``, in order.

    ``type_head`` is the instance type as written after the class name, e.g.
    ``ByteSize32`` or ``(TxMeasure blk)``.
    """
    lines = _source(path)
    for i, ln in enumerate(lines):
        if not ln.startswith("instance"):
            continue
        j, head = i, []
        while True:
            head.append(lines[j].split("--")[0])
            if re.search(r"\bwhere\s*$", lines[j]):
                break
            j += 1
            if j == len(lines) or (lines[j] and not lines[j][0].isspace()):
                break
        target = " ".join(head).split("=>")[-1]
        if not re.search(rf"\b{class_name}\s+{re.escape(type_head)}\s+where\b", target):
            continue
        methods = []
        for body in lines[j + 1 :]:
            if body and not body[0].isspace():
                break
            if m := re.match(r"^  ([a-z]\w*)\b[^=]*=", body):
                if m.group(1) not in methods:
                    methods.append(m.group(1))
        return methods
    raise AssertionError(f"instance {class_name} {type_head} not found in {path.name}")


def _protocol_members(cls: type) -> list[str]:
    return [
        n
        for n, v in vars(cls).items()
        if not n.startswith("_") and (callable(v) or isinstance(v, (property, classmethod)))
    ]


# ---------------------------------------------------------------------------
# Records and classes
# ---------------------------------------------------------------------------

# Leios/Peras members of the 11.2.4 records and classes. They are NEW (plan
# §7.2), so the M7 contracts leave them out; for Conway they are inert
# (``fbPerasCert`` is always ``Nothing``, the endorser-block capacity is zero).
NEW_ABSENT = {
    "MempoolMeasure": {"mmTxEbMeasure"},  # API.hs:474
    "ForgeBlockArgs": {"fbPerasCert"},  # Forging.hs:242
    "TxLimits": {"txEbMeasure", "ebCapacityTxMeasure", "mempoolEbReservation"},  # :462-495
}


def _expected(name: str, haskell: list[str], cls: type, got: list[str]) -> list[str]:
    """The Haskell members without ``NEW_ABSENT[name]``, which must be in Haskell, not Python."""
    absent = NEW_ABSENT.get(name, set())
    stale = absent - set(haskell)
    assert not stale, f"NEW_ABSENT[{name}] names {stale}, no longer in the Haskell source"
    present = {_snake(m) for m in absent} & set(got)
    assert not present, f"{cls.__name__} has NEW (Leios/Peras) members {present}"
    return [_snake(m) for m in haskell if m not in absent]


# (Haskell file, Haskell record, Python class). Protocols list their members
# in record order; dataclasses their fields.
RECORDS = [
    (API_HS, "Mempool", mempool_api.Mempool),
    (API_HS, "MempoolSnapshot", mempool_api.MempoolSnapshot),
    (API_HS, "MempoolTimeoutConfig", mempool_api.MempoolTimeoutConfig),
    (API_HS, "MempoolMeasure", mempool_api.MempoolMeasure),
    (CAPACITY_HS, "MempoolSize", mempool_api.MempoolSize),
    (SUPPORTS_HS, "TxMeasure", sm.TxMeasure),
    (SUPPORTS_HS, "ReapplyTxsResult", sm.ReapplyTxsResult),
    (SUPPORTS_HS, "Invalidated", sm.Invalidated),
    (SUPPORTS_HS, "ByteSize32", sm.ByteSize32),
    (SUPPORTS_HS, "IgnoringOverflow", sm.IgnoringOverflow),
    (FORGING_HS, "BlockForging", forge_api.BlockForging),
    (FORGING_HS, "ForgeBlockArgs", forge_api.ForgeBlockArgs),
    (FORGING_HS, "MkBlockForging", forge_api.MkBlockForging),
    (FORGE_HS, "BlockContext", forge_api.BlockContext),
    (NODEKERNEL_HS, "NodeKernel", kernel_api.NodeKernel),
    (NODEKERNEL_HS, "NodeKernelArgs", kernel_api.NodeKernelArgs),
    (UTIL_STM_HS, "Watcher", rr.Watcher),
]

CLASSES = [
    (SUPPORTS_HS, "LedgerSupportsMempool", sm.LedgerSupportsMempool),
    (SUPPORTS_HS, "TxLimits", sm.TxLimits),
    (SUPPORTS_HS, "HasTxId", sm.HasTxId),
    (SUPPORTS_HS, "ConvertRawTxId", sm.ConvertRawTxId),
    (SUPPORTS_HS, "HasTxs", sm.HasTxs),
    (SUPPORTS_HS, "HasByteSize", sm.HasByteSize),
    (SUPPORTS_HS, "TxMeasurePhase1Metrics", sm.TxMeasurePhase1Metrics),
    (SUPPORTS_HS, "TxMeasurePhase2Metrics", sm.TxMeasurePhase2Metrics),
]


def test_records_copy_the_haskell_fields_in_order():
    bad = []
    for path, name, cls in RECORDS:
        fields = record_fields(path, name)
        assert fields, f"no fields parsed for {name} in {path.name}"
        got = (
            [f.name for f in dataclasses.fields(cls)]
            if dataclasses.is_dataclass(cls)
            else _protocol_members(cls)
        )
        expected = _expected(name, fields, cls, got)
        if got != expected:
            bad.append(f"{name} ({path.name}): Haskell {expected}, Python {got}")
    assert not bad, "\n".join(bad)


def test_classes_copy_the_haskell_methods_in_order():
    bad = []
    for path, name, cls in CLASSES:
        methods = class_methods(path, name)
        assert methods, f"no methods parsed for class {name} in {path.name}"
        got = _protocol_members(cls)
        expected = _expected(name, methods, cls, got)
        if got != expected:
            bad.append(f"class {name} ({path.name}): Haskell {expected}, Python {got}")
    assert not bad, "\n".join(bad)


# (Haskell file, class, instance type as written, Python class). The Python
# class must define every method of the Haskell instance. ``Measure``'s
# ``zero`` of the generic containers (``TxMeasure``, ``MempoolMeasure``) needs
# the component types and is built at the use site, so those instances are not
# listed; their ``plus``/``min``/``max`` are checked through ``RECORDS``' types.
INSTANCES = [
    (SUPPORTS_HS, "HasByteSize", "ByteSize32", sm.ByteSize32),
    (SUPPORTS_HS, "TxMeasurePhase1Metrics", "ByteSize32", sm.ByteSize32),
    (SUPPORTS_HS, "Measure", "(IgnoringOverflow ByteSize32)", sm.ByteSize32),
    (SUPPORTS_HS, "HasByteSize", "(TxMeasure blk)", sm.TxMeasure),
    (SUPPORTS_HS, "TxMeasurePhase1Metrics", "(TxMeasure blk)", sm.TxMeasure),
    (SUPPORTS_HS, "TxMeasurePhase2Metrics", "(TxMeasure blk)", sm.TxMeasure),
    (SUPPORTS_HS, "Measure", "TrivialTxMeasurePhase2", sm.TrivialTxMeasurePhase2),
    (SUPPORTS_HS, "TxMeasurePhase2Metrics", "TrivialTxMeasurePhase2", sm.TrivialTxMeasurePhase2),
    (API_HS, "HasByteSize", "(MempoolMeasure blk)", mempool_api.MempoolMeasure),
    (API_HS, "TxMeasurePhase1Metrics", "(MempoolMeasure blk)", mempool_api.MempoolMeasure),
    (API_HS, "TxMeasurePhase2Metrics", "(MempoolMeasure blk)", mempool_api.MempoolMeasure),
    (API_HS, "Measure", "DiffTimeMeasure", mempool_api.DiffTimeMeasure),
]


def test_instances_define_every_haskell_method():
    bad = []
    for path, cls_name, type_head, cls in INSTANCES:
        expected = [_snake(m) for m in instance_methods(path, cls_name, type_head)]
        assert expected, f"no methods parsed for instance {cls_name} {type_head}"
        missing = [m for m in expected if not callable(getattr(cls, m, None))]
        if missing:
            bad.append(f"instance {cls_name} {type_head}: {cls.__name__} lacks {missing}")
    assert not bad, "\n".join(bad)


def test_byte_size32_wraps_like_word32_and_mempool_size_is_a_monoid():
    """``Measure (IgnoringOverflow ByteSize32)`` is ``Word32`` arithmetic (SupportsMempool.hs:549-553).

    ``MempoolSize``'s ``<>`` adds both ``Word32`` fields (Capacity.hs:109-110).
    """
    word32_max = (1 << 32) - 1
    assert sm.ByteSize32(word32_max).plus(sm.ByteSize32(2)) == sm.ByteSize32(1)
    big = mempool_api.MempoolSize(word32_max, sm.ByteSize32(word32_max))
    one = mempool_api.MempoolSize(1, sm.ByteSize32(1))
    assert big.plus(one) == mempool_api.MempoolSize(0, sm.ByteSize32(0))
    assert mempool_api.MempoolSize.mempty().plus(one) == one


# ---------------------------------------------------------------------------
# Sum types
# ---------------------------------------------------------------------------

ENUMS = [
    (API_HS, "AddTxOnBehalfOf", mempool_api.AddTxOnBehalfOf),
    (SUPPORTS_HS, "WhetherToIntervene", sm.WhetherToIntervene),
    (SUPPORTS_HS, "WhatToDoWithTxDiffs", sm.WhatToDoWithTxDiffs),
]

# (Haskell file, Haskell type, Python module holding one class per constructor)
SUMS = [
    (API_HS, "MempoolAddTxResult", mempool_api),
    (API_HS, "ForgeLedgerState", mempool_api),
    (API_HS, "DiffTimeMeasure", None),  # one Python class; checked below
    (CAPACITY_HS, "MempoolCapacityBytesOverride", mempool_api),
    (FORGING_HS, "ForgeStateUpdateInfo", forge_api),
    (FORGING_HS, "ShouldForge", forge_api),
    (FORGING_HS, "UpdateInfo", forge_api),
]


def test_sum_types_have_every_haskell_constructor():
    bad = []
    for path, name, cls in ENUMS:
        expected = constructors(path, name)
        got = [m.value for m in cls]
        assert issubclass(cls, enum.Enum)
        if got != expected:
            bad.append(f"enum {name}: Haskell {expected}, Python {got}")
    for path, name, module in SUMS:
        expected = constructors(path, name)
        assert expected, f"no constructors parsed for {name}"
        if module is None:
            assert expected == ["FiniteDiffTimeMeasure", "InfiniteDiffTimeMeasure"]
            continue
        missing = [c for c in expected if not isinstance(getattr(module, c, None), type)]
        if missing:
            bad.append(f"{name}: constructors without a Python class: {missing}")
    assert not bad, "\n".join(bad)


# ---------------------------------------------------------------------------
# Export lists
# ---------------------------------------------------------------------------

# Exported Haskell names with no Python value of their own, and why.
TYPE_LEVEL = {
    # type/data families: PEP 695 type parameters of the Protocols
    "ApplyTxErr",
    "GenTx",
    "GenTxId",
    "TxId",
    "Validated",
    "InputTxDiffs",
    "CannotForge",
    "ForgeStateInfo",
    "ForgeStateUpdateError",
    # type-level casts with no runtime effect
    "castForgeStateUpdateInfo",
    # re-exports owned elsewhere
    "SizeInBytes",  # ouroboros-network SizeInBytes (m7.7.0): an int
    "TraceForgeEvent",  # Node.Tracers; its constructors live in forge.trace (m7.8.15a)
}

# Haskell constructor names re-used as the Python sum type's name.
SUM_ALIASES = {"ShouldForge": "ShouldForgeOutcome"}

EXPORTS = [
    (API_HS, mempool_api),
    (SUPPORTS_HS, sm),
    (FORGING_HS, forge_api),
    (NODEKERNEL_HS, kernel_api),
]


def test_every_haskell_export_has_a_python_counterpart():
    bad = []
    for path, module in EXPORTS:
        names = exports(path)
        assert names, f"no export list parsed in {path.name}"
        for name in names:
            if name in TYPE_LEVEL:
                continue
            candidates = {name, _snake(name), SUM_ALIASES.get(name, name)}
            if not any(hasattr(module, c) for c in candidates):
                bad.append(
                    f"{path.name} exports {name}; {module.__name__} has none of {candidates}"
                )
    assert not bad, "\n".join(bad)


# ---------------------------------------------------------------------------
# Values from cardano-node
# ---------------------------------------------------------------------------


def test_mempool_timeout_defaults_match_pom():
    """POM.hs resolves all-unset ``MempoolTimeout*`` keys to ``(1, 1.5, 5)``."""
    text = "\n".join(_source(POM_HS))
    m = re.search(
        r"\(Nothing, Nothing, Nothing\)\s*->\s*pure\s*\(([\d.]+),\s*([\d.]+),\s*([\d.]+)\)", text
    )
    assert m, "POM.hs no longer has the all-unset mempool timeout default"
    soft, hard, capacity = (float(x) for x in m.groups())
    assert mempool_api.MEMPOOL_TIMEOUT_DEFAULTS == mempool_api.MempoolTimeoutConfig(
        mempool_timeout_soft=soft, mempool_timeout_hard=hard, mempool_timeout_capacity=capacity
    )
    assert "Mempool timeouts must be either all set or all unset" in text


# ---------------------------------------------------------------------------
# The fake implements the whole record
# ---------------------------------------------------------------------------


def test_fake_mempool_implements_the_haskell_record():
    """FakeMempool (consumer tests only) has every ``Mempool`` and ``MempoolSnapshot`` field."""
    missing = [
        f for f in map(_snake, record_fields(API_HS, "Mempool")) if not hasattr(FakeMempool, f)
    ]
    missing += [
        f
        for f in map(_snake, record_fields(API_HS, "MempoolSnapshot"))
        if not hasattr(FakeMempoolSnapshot, f)
        and f not in {fld.name for fld in dataclasses.fields(FakeMempoolSnapshot)}
    ]
    assert not missing, f"FakeMempool lacks record fields: {missing}"
