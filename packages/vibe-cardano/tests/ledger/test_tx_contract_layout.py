"""Golden: the m7.4.0a tx-rule contracts match the vendored Haskell declarations.

The S0b ruling of 2026-12-26 (rework plan, Conventions: "When a contract module
is verified") checks a contract module's shape against the pinned Haskell
source: every record's fields, in order, and every constructor. m7.4.0b's
golden (``test_state_contract_layout.py``) does that for the state contracts;
this file does it for m7.4.0a's six modules (``ledger/core/base_types.py``,
``ledger/core/coin.py``, ``ledger/small_steps.py``,
``ledger/eras/conway/pparams.py``, ``ledger/api/mempool.py``,
``ledger/eras/shelley/api/validation.py``) and for the two genesis modules of
m7.4.0b that its golden does not list (``ledger/eras/{shelley,conway}/genesis.py``).
It reuses that golden's Haskell declaration parser.

Each row names the Python class, the vendored file and the Haskell constructor.
A record must have the Haskell fields in the same order. The Python names drop
Haskell's record prefixes (``pvMajor`` -> ``major``, ``vtStAnnTx`` ->
``st_ann_tx``), so a field matches when, ignoring case and underscores, the
Haskell name equals the Python name, ends with it or starts with it. A
positional constructor must have as many fields; ``TRC``'s one tuple argument
is three Python fields. Sum types and enums are in Haskell constructor order.
The two Python-only wrappers (``STSFailures``, the ``Left`` of
``applySTSOptsEither``; ``_Opts``, a private bundle) have no Haskell record.
"""

from __future__ import annotations

import dataclasses
import enum
import importlib
import importlib.util
import sys
import typing
from pathlib import Path

import pytest

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
_HELPERS = Path(__file__).with_name("test_state_contract_layout.py")


def _load_helpers():
    spec = importlib.util.spec_from_file_location("_state_contract_layout", _HELPERS)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


H = _load_helpers()

VC = "vibe.cardano.ledger"
BT = "cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs"
NZ = "cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes/NonZero.hs"
SLOT = "cardano-base/cardano-slotting/src/Cardano/Slotting/Slot.hs"
COIN = "cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Coin.hs"
STS = "cardano-ledger/libs/small-steps/src/Control/State/Transition/Extended.hs"
CPP = "cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs"
SPP = "cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs"
LEDGER = "cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledger.hs"
MEMPOOL = "cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Mempool.hs"
CONWAY = "cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway.hs"
VALIDATION = "cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Validation.hs"
CHAIN = "cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Chain.hs"
SGEN = "cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs"
CGEN = "cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Genesis.hs"

# (module, Python class, vendored file, Haskell constructor)
RECORDS: list[tuple[str, str, str, str]] = [
    (f"{VC}.core.base_types", "ProtVer", BT, "ProtVer"),
    (f"{VC}.core.base_types", "Url", BT, "Url"),
    (f"{VC}.core.base_types", "DnsName", BT, "DnsName"),
    (f"{VC}.core.base_types", "Port", BT, "Port"),
    (f"{VC}.core.base_types", "EpochInterval", SLOT, "EpochInterval"),
    (f"{VC}.core.base_types", "TxIx", BT, "TxIx"),
    (f"{VC}.core.base_types", "CertIx", BT, "CertIx"),
    (f"{VC}.core.base_types", "NonZero", NZ, "NonZero"),
    (f"{VC}.core.base_types", "BlocksMade", BT, "BlocksMade"),
    (f"{VC}.core.base_types", "Mismatch", BT, "Mismatch"),
    (f"{VC}.core.base_types", "ActiveSlotCoeff", BT, "ActiveSlotCoeff"),
    (f"{VC}.core.base_types", "Globals", BT, "Globals"),
    (f"{VC}.core.coin", "Coin", COIN, "Coin"),
    (f"{VC}.core.coin", "DeltaCoin", COIN, "DeltaCoin"),
    (f"{VC}.core.coin", "CompactCoin", COIN, "CompactCoin"),
    (f"{VC}.core.coin", "CompactDeltaCoin", COIN, "CompactDeltaCoin"),
    (f"{VC}.core.coin", "CoinPerByte", COIN, "CoinPerByte"),
    (f"{VC}.small_steps", "IRC", STS, "IRC"),
    (f"{VC}.small_steps", "TRC", STS, "TRC"),
    (f"{VC}.small_steps", "ApplySTSOpts", STS, "ApplySTSOpts"),
    (f"{VC}.small_steps", "STSResult", STS, "STSResult"),
    (f"{VC}.small_steps", "AssertionViolation", STS, "AssertionViolation"),
    (f"{VC}.eras.conway.pparams", "PPGroups", CPP, "PPGroups"),
    (f"{VC}.eras.conway.pparams", "PoolVotingThresholds", CPP, "PoolVotingThresholds"),
    (f"{VC}.eras.conway.pparams", "DRepVotingThresholds", CPP, "DRepVotingThresholds"),
    (f"{VC}.eras.conway.pparams", "ConwayPParams", CPP, "ConwayPParams"),
    (f"{VC}.api.mempool", "LedgerEnv", LEDGER, "LedgerEnv"),
    (f"{VC}.api.mempool", "ApplyTxError", CONWAY, "ConwayApplyTxError"),
    (f"{VC}.api.mempool", "ValidatedTx", MEMPOOL, "ValidatedTx"),
    (f"{VC}.api.mempool", "Validated", MEMPOOL, "Validated"),
    (
        f"{VC}.eras.shelley.api.validation",
        "BlockTransitionError",
        VALIDATION,
        "BlockTransitionErrorInternal",
    ),
    (f"{VC}.eras.shelley.api.validation", "ChainChecksPParams", CHAIN, "ChainChecksPParams"),
    (f"{VC}.eras.shelley.genesis", "NominalDiffTimeMicro", SGEN, "NominalDiffTimeMicro"),
    (f"{VC}.eras.shelley.genesis", "ShelleyGenesisPParams", SPP, "ShelleyPParams"),
    (f"{VC}.eras.shelley.genesis", "ShelleyGenesisStaking", SGEN, "ShelleyGenesisStaking"),
    (f"{VC}.eras.shelley.genesis", "ShelleyExtraConfig", SGEN, "ShelleyExtraConfig"),
    (f"{VC}.eras.shelley.genesis", "ShelleyGenesis", SGEN, "ShelleyGenesis"),
    (f"{VC}.eras.conway.genesis", "UpgradeConwayPParams", CPP, "UpgradeConwayPParams"),
    (f"{VC}.eras.conway.genesis", "ConwayExtraConfig", CGEN, "ConwayExtraConfig"),
    (f"{VC}.eras.conway.genesis", "ConwayGenesis", CGEN, "ConwayGenesis"),
]

# (module, Python union alias, vendored file, Haskell type): constructor order and fields.
SUMS: list[tuple[str, str, str, str]] = [
    (f"{VC}.small_steps", "ValidationPolicy", STS, "ValidationPolicy"),
    (f"{VC}.small_steps", "Assertion", STS, "Assertion"),
    (f"{VC}.eras.shelley.api.validation", "ChainPredicateFailure", CHAIN, "ChainPredicateFailure"),
    (f"{VC}.eras.shelley.genesis", "InjectionData", SGEN, "InjectionData"),
]

# (module, Python enum, vendored file, Haskell type): constructor order.
ENUMS: list[tuple[str, str, str, str]] = [
    (f"{VC}.core.base_types", "Network", BT, "Network"),
    (f"{VC}.small_steps", "AssertionPolicy", STS, "AssertionPolicy"),
    (f"{VC}.small_steps", "EventPolicy", STS, "EventPolicy"),
    (f"{VC}.eras.conway.pparams", "DRepGroup", CPP, "DRepGroup"),
    (f"{VC}.eras.conway.pparams", "StakePoolGroup", CPP, "StakePoolGroup"),
]

#: Dataclasses of these modules with no Haskell record, and why.
NO_HASKELL_RECORD = {
    "STSFailures": "the Left (NonEmpty (PredicateFailure s)) of applySTSOptsEither",
    "_Opts": "private bundle of the three ApplySTSOpts policies",
    # Members of a union in SUMS are checked there.
    "ValidateAll": "ValidationPolicy constructor",
    "ValidateNone": "ValidationPolicy constructor",
    "ValidateSuchThat": "ValidationPolicy constructor",
    "PreCondition": "Assertion constructor",
    "PostCondition": "Assertion constructor",
    "HeaderSizeTooLargeCHAIN": "ChainPredicateFailure constructor",
    "BlockSizeTooLargeCHAIN": "ChainPredicateFailure constructor",
    "ObsoleteNodeCHAIN": "ChainPredicateFailure constructor",
    "NoInjection": "InjectionData constructor",
    "InjectionFromFile": "InjectionData constructor",
    "EmbeddedInjection": "InjectionData constructor",
    "Nonce": "Nonce | NeutralNonce in one class; checked by test_nonce_constructors",
    # Type synonyms / HKD instances of a record checked above.
    "PParamsUpdate": "ConwayPParams StrictMaybe; checked by test_pparams_update_is_conway_pparams",
}

#: ``type MempoolEnv era = LedgerEnv era`` (Mempool.hs:346).
MEMPOOL_ENV_ALIAS = (MEMPOOL, "type MempoolEnv era = LedgerEnv era")


def _norm(name: str) -> str:
    return name.replace("_", "").replace("'", "").lower()


def _same_field(py: str, hs: str) -> bool:
    p, h = _norm(py), _norm(hs)
    return p == h or h.endswith(p) or (len(p) >= 3 and h.startswith(p))


def _lines(rel: str) -> list[str]:
    path = REPO / "vendor" / rel
    assert path.is_file(), f"vendor/{rel} is missing: check out the pinned submodule"
    return path.read_text().split("\n")


def _check_fields(cls: type, text: str) -> None:
    py = [f.name for f in dataclasses.fields(cls)]
    hs = H._record_fields(text)
    if hs is None:
        arity = H._positional_arity(text)
        tuple_arity = text.strip().startswith("(") and text.strip().count(",") + 1
        assert len(py) in (arity, tuple_arity if arity == 1 else -1), (cls.__name__, py, text)
        return
    assert len(py) == len(hs), (cls.__name__, py, hs)
    bad = [(p, h) for p, h in zip(py, hs, strict=True) if not _same_field(p, h)]
    assert not bad, f"{cls.__name__}: fields out of Haskell order or renamed: {bad}"


@pytest.mark.parametrize(("module", "name", "rel", "ctor"), RECORDS, ids=[r[1] for r in RECORDS])
def test_record_matches_haskell(module: str, name: str, rel: str, ctor: str) -> None:
    cls = getattr(importlib.import_module(module), name)
    _, text = H._constructor(_lines(rel), ctor)
    _check_fields(cls, text)


@pytest.mark.parametrize(("module", "alias", "rel", "hs_type"), SUMS, ids=[s[1] for s in SUMS])
def test_sum_constructor_order(module: str, alias: str, rel: str, hs_type: str) -> None:
    lines = _lines(rel)
    union = getattr(importlib.import_module(module), alias)
    value = getattr(union, "__value__", union)
    members = [typing.get_origin(m) or m for m in typing.get_args(value)]
    assert [m.__name__ for m in members] == H._sum_constructors(lines, hs_type)
    for member in members:
        _, text = H._constructor(lines, member.__name__)
        _check_fields(member, text)


@pytest.mark.parametrize(("module", "name", "rel", "hs_type"), ENUMS, ids=[e[1] for e in ENUMS])
def test_enum_constructor_order(module: str, name: str, rel: str, hs_type: str) -> None:
    py_enum = getattr(importlib.import_module(module), name)
    assert issubclass(py_enum, enum.Enum)
    hs = H._sum_constructors(_lines(rel), hs_type)
    assert [_norm(m.name) for m in py_enum] == [_norm(c) for c in hs]


def test_pparams_update_is_conway_pparams() -> None:
    """``PParamsUpdate`` is the record at ``StrictMaybe`` minus ``HKDNoUpdate`` fields."""
    mod = importlib.import_module(f"{VC}.eras.conway.pparams")
    full = [f.name for f in dataclasses.fields(mod.ConwayPParams)]
    update = [f.name for f in dataclasses.fields(mod.PParamsUpdate)]
    _, text = H._constructor(_lines(CPP), "ConwayPParams")
    no_update = [
        f
        for f, decl in zip(H._record_fields(text), text.strip()[1:].split(","), strict=False)
        if "HKDNoUpdate" in decl
    ]
    assert no_update == ["cppProtocolVersion"]
    assert update == [f for f in full if f != "cpp_protocol_version"]


def test_nonce_constructors() -> None:
    """``data Nonce = Nonce !(Hash Blake2b_256 Nonce) | NeutralNonce``: ``hash=None`` is the second."""
    mod = importlib.import_module(f"{VC}.core.base_types")
    lines = _lines(BT)
    assert H._sum_constructors(lines, "Nonce") == ["Nonce", "NeutralNonce"]
    _, text = H._constructor(lines, "Nonce")
    assert H._positional_arity(text) == len(dataclasses.fields(mod.Nonce)) == 1
    assert mod.NEUTRAL_NONCE == mod.Nonce(None)


def test_mempool_env_is_ledger_env() -> None:
    mod = importlib.import_module(f"{VC}.api.mempool")
    rel, decl = MEMPOOL_ENV_ALIAS
    assert any(line.strip() == decl for line in _lines(rel))
    assert mod.MempoolEnv is mod.LedgerEnv


def test_every_record_is_checked() -> None:
    """No dataclass of these modules escapes the tables above."""
    modules = {r[0] for r in RECORDS} | {s[0] for s in SUMS} | {e[0] for e in ENUMS}
    listed = {r[1] for r in RECORDS} | set(NO_HASKELL_RECORD)
    missing = sorted(
        f"{m}.{n}"
        for m in modules
        for n, obj in vars(importlib.import_module(m)).items()
        if isinstance(obj, type)
        and dataclasses.is_dataclass(obj)
        and obj.__module__ == m
        and obj.__name__ == n  # not a Python alias (MempoolEnv = LedgerEnv)
        and n not in listed
    )
    assert not missing, f"dataclasses with no Haskell layout check: {missing}"


def test_checker_rejects_reordered_and_missing_fields() -> None:
    """Mutants: the field check fails on a swapped, dropped or renamed field."""
    _, text = H._constructor(_lines(BT), "ActiveSlotCoeff")

    @dataclasses.dataclass
    class Swapped:
        log: int
        val: int

    @dataclasses.dataclass
    class Dropped:
        val: int

    @dataclasses.dataclass
    class Renamed:
        val: int
        logarithm: int

    for mutant in (Swapped, Dropped, Renamed):
        with pytest.raises(AssertionError):
            _check_fields(mutant, text)


def test_card_method_names() -> None:
    """VNODE-439: the brief's names, at their final paths."""
    mempool = importlib.import_module(f"{VC}.api.mempool")
    validation = importlib.import_module(f"{VC}.eras.shelley.api.validation")
    for name in ("apply_tx", "reapply_tx"):
        assert callable(getattr(mempool, name)), name
    assert callable(mempool.ApplyTxError.to_cbor)
    for name in ("apply_block_either", "apply_block_no_validation", "chain_checks"):
        assert callable(getattr(validation, name)), name
