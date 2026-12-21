"""Which ledger languages, Plutus Core versions and builtins each protocol version allows.

Port of ``PlutusLedgerApi.Common.Versions`` (plutus-ledger-api 1.71.0.0,
``vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/Common/Versions.hs``,
written ``Versions.hs`` below). Availability is a function of **both** the
ledger language and the major protocol version (review finding PLU-5): for
example PlutusV1 gains batches 2-6 and Plutus Core 1.1.0 only at
``vanRossemPV`` (PV 11), and ``maxBoundsByPV`` tightens the constant limits from
PV 11.

Consumers: ``deserialiseScript``'s ``checkBuiltin``/``checkConstant``/
``checkConstr`` hooks and ``mkTermToEvaluate``'s version check (module 5.7),
and through them the ledger's ``isValidPlutus`` (5.8).

Representation choices (each one is a value-level stand-in for a Haskell type
defined by another S5 module, so no type is defined twice):

* ``PlutusLedgerLanguage`` is the ledger's
  :class:`~vibe.cardano.ledger.core.plutus.language.Language`. The two Haskell
  enums have the same constructors in the same order (Versions.hs:93-102 and
  cardano-ledger-core ``Cardano/Ledger/Plutus/Language.hs:273-278``), so one
  ``IntEnum`` serves both; ``test_versions.py`` checks that against the
  vendored sources.
* A builtin is named by its ``DefaultFun`` constructor (``show``), e.g.
  ``"VerifyEd25519Signature"``. The ``DefaultFun`` enum itself belongs to the
  plutus-core AST (modules 5.1/5.5a); its member names are these strings.
* A Plutus Core language version (``PlutusCore.Version``, derived ``Ord`` on
  major, minor, patch) is the tuple ``(major, minor, patch)``, which orders the
  same way.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import takewhile
from types import MappingProxyType

from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.plutus.ledger_api.protocol_versions import (
    INT_MAX_BOUND,
    MajorProtocolVersion,
    alonzo_pv,
    chang_pv,
    dijkstra_pv,
    future_pv,
    plomin_pv,
    valentine_pv,
    van_rossem_pv,
    vasil_pv,
)

__all__ = [
    "BATCH1",
    "BATCH2",
    "BATCH3",
    "BATCH4",
    "BATCH4A",
    "BATCH4B",
    "BATCH5",
    "BATCH6",
    "BATCH7",
    "MaxBounds",
    "PLC_VERSION_100",
    "PLC_VERSION_110",
    "PLC_VERSION_120",
    "PlcVersion",
    "PlutusLedgerLanguage",
    "builtins_available_in",
    "builtins_introduced_in",
    "ledger_language_introduced_in",
    "ledger_languages_available_in",
    "max_bounds_by_pv",
    "plc_versions_available_in",
    "plc_versions_introduced_in",
]

PlutusLedgerLanguage = Language
"""``data PlutusLedgerLanguage = PlutusV1 | PlutusV2 | PlutusV3 | PlutusV4`` (Versions.hs:93-102)."""

PlcVersion = tuple[int, int, int]
"""``PlutusCore.Version`` as ``(major, minor, patch)``."""

PLC_VERSION_100: PlcVersion = (1, 0, 0)
"""``plcVersion100 = Version 1 0 0`` (plutus-core ``PlutusCore/Version.hs:64``)."""

PLC_VERSION_110: PlcVersion = (1, 1, 0)
"""``plcVersion110 = Version 1 1 0`` (``PlutusCore/Version.hs:68``): adds ``constr``/``case``."""

PLC_VERSION_120: PlcVersion = (1, 2, 0)
"""``plcVersion120 = Version 1 2 0`` (``PlutusCore/Version.hs:72``). Dijkstra only."""


# --- Ledger languages -------------------------------------------------------


_LEDGER_LANGUAGE_INTRODUCED_IN: Mapping[Language, MajorProtocolVersion] = MappingProxyType(
    {
        Language.PlutusV1: alonzo_pv,
        Language.PlutusV2: vasil_pv,
        Language.PlutusV3: chang_pv,
        Language.PlutusV4: dijkstra_pv,
    }
)


def ledger_language_introduced_in(ll: PlutusLedgerLanguage) -> MajorProtocolVersion:
    """The protocol version that introduced ``ll``.

    Haskell: ``ledgerLanguageIntroducedIn`` (Versions.hs:109-114).
    """
    return _LEDGER_LANGUAGE_INTRODUCED_IN[Language(ll)]


def ledger_languages_available_in(pv: int) -> frozenset[PlutusLedgerLanguage]:
    """The ledger languages available at major protocol version ``pv``.

    Haskell: ``ledgerLanguagesAvailableIn`` (Versions.hs:121-123): a
    ``takeWhile`` over the languages in ``Enum`` order, so it relies (as
    Haskell does) on later languages never being introduced earlier.
    """
    return frozenset(takewhile(lambda ll: ledger_language_introduced_in(ll) <= pv, Language))


def _collect_up_to(m: Mapping[MajorProtocolVersion, frozenset], pv: int) -> frozenset:
    """``collectUpTo``: the union of every entry whose key is ``<= pv`` (Versions.hs:127-135)."""
    out: frozenset = frozenset()
    for key in sorted(m):
        if key > pv:
            break
        out |= m[key]
    return out


# --- Builtin batches (Versions.hs:156-313; "DO NOT CHANGE THIS") -------------

BATCH1: tuple[str, ...] = (
    "AddInteger",
    "SubtractInteger",
    "MultiplyInteger",
    "DivideInteger",
    "QuotientInteger",
    "RemainderInteger",
    "ModInteger",
    "EqualsInteger",
    "LessThanInteger",
    "LessThanEqualsInteger",
    "AppendByteString",
    "ConsByteString",
    "SliceByteString",
    "LengthOfByteString",
    "IndexByteString",
    "EqualsByteString",
    "LessThanByteString",
    "LessThanEqualsByteString",
    "Sha2_256",
    "Sha3_256",
    "Blake2b_256",
    "VerifyEd25519Signature",
    "AppendString",
    "EqualsString",
    "EncodeUtf8",
    "DecodeUtf8",
    "IfThenElse",
    "ChooseUnit",
    "Trace",
    "FstPair",
    "SndPair",
    "ChooseList",
    "MkCons",
    "HeadList",
    "TailList",
    "NullList",
    "ChooseData",
    "ConstrData",
    "MapData",
    "ListData",
    "IData",
    "BData",
    "UnConstrData",
    "UnMapData",
    "UnListData",
    "UnIData",
    "UnBData",
    "EqualsData",
    "MkPairData",
    "MkNilData",
    "MkNilPairData",
)
"""``batch1`` (Versions.hs:156-209): the Alonzo builtins."""

BATCH2: tuple[str, ...] = ("SerialiseData",)
"""``batch2`` (Versions.hs:212-214)."""

BATCH3: tuple[str, ...] = ("VerifyEcdsaSecp256k1Signature", "VerifySchnorrSecp256k1Signature")
"""``batch3`` (Versions.hs:217-219): the SECP256k1 builtins."""

BATCH4A: tuple[str, ...] = (
    "Bls12_381_G1_add",
    "Bls12_381_G1_neg",
    "Bls12_381_G1_scalarMul",
    "Bls12_381_G1_equal",
    "Bls12_381_G1_hashToGroup",
    "Bls12_381_G1_compress",
    "Bls12_381_G1_uncompress",
    "Bls12_381_G2_add",
    "Bls12_381_G2_neg",
    "Bls12_381_G2_scalarMul",
    "Bls12_381_G2_equal",
    "Bls12_381_G2_hashToGroup",
    "Bls12_381_G2_compress",
    "Bls12_381_G2_uncompress",
    "Bls12_381_millerLoop",
    "Bls12_381_mulMlResult",
    "Bls12_381_finalVerify",
    "Keccak_256",
    "Blake2b_224",
)
"""``batch4a`` (Versions.hs:226-247): BLS12-381, Keccak-256 and Blake2b-224."""

BATCH4B: tuple[str, ...] = ("IntegerToByteString", "ByteStringToInteger")
"""``batch4b`` (Versions.hs:263-265): enabled in V3 at PV 9 and in V2 at PV 10."""

BATCH4: tuple[str, ...] = BATCH4A + BATCH4B
"""``batch4 = batch4a ++ batch4b`` (Versions.hs:268-269)."""

BATCH5: tuple[str, ...] = (
    "AndByteString",
    "OrByteString",
    "XorByteString",
    "ComplementByteString",
    "ReadBit",
    "WriteBits",
    "ReplicateByte",
    "ShiftByteString",
    "RotateByteString",
    "CountSetBits",
    "FindFirstSetBit",
    "Ripemd_160",
)
"""``batch5`` (Versions.hs:272-286): the bitwise builtins and RIPEMD-160."""

BATCH6: tuple[str, ...] = (
    "ExpModInteger",
    "DropList",
    "LengthOfArray",
    "ListToArray",
    "IndexArray",
    "Bls12_381_G1_multiScalarMul",
    "Bls12_381_G2_multiScalarMul",
    "InsertCoin",
    "LookupCoin",
    "UnionValue",
    "ValueContains",
    "ValueData",
    "UnValueData",
    "ScaleValue",
)
"""``batch6`` (Versions.hs:291-307): the van Rossem (PV 11) builtins."""

BATCH7: tuple[str, ...] = (
    "MultiIndexArray",
    "Policies",
    "AssetCount",
    "KeepPolicies",
    "DropPolicies",
)
"""``batch7`` (Versions.hs:311-313): implemented, not approved; keyed at ``futurePV``."""


def _builtin_table(
    rows: Iterable[tuple[MajorProtocolVersion, tuple[str, ...]]],
) -> Mapping[MajorProtocolVersion, frozenset[str]]:
    return MappingProxyType({pv: frozenset(funs) for pv, funs in rows})


_BUILTINS_INTRODUCED_IN: Mapping[Language, Mapping[MajorProtocolVersion, frozenset[str]]] = (
    MappingProxyType(
        {
            Language.PlutusV1: _builtin_table(
                [
                    (alonzo_pv, BATCH1),
                    (van_rossem_pv, BATCH2 + BATCH3 + BATCH4 + BATCH5 + BATCH6),
                    (future_pv, BATCH7),
                ]
            ),
            Language.PlutusV2: _builtin_table(
                [
                    (vasil_pv, BATCH1 + BATCH2),
                    (valentine_pv, BATCH3),
                    (plomin_pv, BATCH4B),
                    (van_rossem_pv, BATCH4A + BATCH5 + BATCH6),
                    (future_pv, BATCH7),
                ]
            ),
            Language.PlutusV3: _builtin_table(
                [
                    (chang_pv, BATCH1 + BATCH2 + BATCH3 + BATCH4),
                    (plomin_pv, BATCH5),
                    (van_rossem_pv, BATCH6),
                    (future_pv, BATCH7),
                ]
            ),
            Language.PlutusV4: _builtin_table(
                [
                    (dijkstra_pv, BATCH1 + BATCH2 + BATCH3 + BATCH4 + BATCH5 + BATCH6),
                    (future_pv, BATCH7),
                ]
            ),
        }
    )
)


def builtins_introduced_in(
    ll: PlutusLedgerLanguage,
) -> Mapping[MajorProtocolVersion, frozenset[str]]:
    """For ``ll``, which builtins each protocol version introduced.

    Haskell: ``builtinsIntroducedIn`` (Versions.hs:320-351). Note that
    PlutusV1 gets batches 2-6 at ``vanRossemPV`` and PlutusV2 gets 4a, 5 and 6
    there; batch 7 sits at ``futurePV``, so no real protocol version enables it.
    """
    return _BUILTINS_INTRODUCED_IN[Language(ll)]


def builtins_available_in(ll: PlutusLedgerLanguage, pv: int) -> frozenset[str]:
    """The builtins a script of ledger language ``ll`` may use at protocol version ``pv``.

    Haskell: ``builtinsAvailableIn = collectUpTo . builtinsIntroducedIn``
    (Versions.hs:355-356). Used by ``deserialiseScript``'s ``checkBuiltin``.
    """
    return _collect_up_to(builtins_introduced_in(ll), pv)


# --- Plutus Core language versions -------------------------------------------

_PLC_VERSIONS_INTRODUCED_IN: Mapping[Language, Mapping[MajorProtocolVersion, frozenset]] = (
    MappingProxyType(
        {
            Language.PlutusV1: MappingProxyType(
                {
                    alonzo_pv: frozenset({PLC_VERSION_100}),
                    van_rossem_pv: frozenset({PLC_VERSION_110}),
                    dijkstra_pv: frozenset({PLC_VERSION_120}),
                }
            ),
            Language.PlutusV2: MappingProxyType(
                {
                    vasil_pv: frozenset({PLC_VERSION_100}),
                    van_rossem_pv: frozenset({PLC_VERSION_110}),
                    dijkstra_pv: frozenset({PLC_VERSION_120}),
                }
            ),
            Language.PlutusV3: MappingProxyType(
                {
                    chang_pv: frozenset({PLC_VERSION_100, PLC_VERSION_110}),
                    dijkstra_pv: frozenset({PLC_VERSION_120}),
                }
            ),
            Language.PlutusV4: MappingProxyType(
                {
                    dijkstra_pv: frozenset({PLC_VERSION_100, PLC_VERSION_110, PLC_VERSION_120}),
                }
            ),
        }
    )
)


def plc_versions_introduced_in(
    ll: PlutusLedgerLanguage,
) -> Mapping[MajorProtocolVersion, frozenset[PlcVersion]]:
    """For ``ll``, which Plutus Core versions each protocol version introduced.

    Haskell: ``plcVersionsIntroducedIn`` (Versions.hs:362-385). Plutus Core
    1.1.0 (``constr``/``case``) reaches PlutusV1 and V2 only at ``vanRossemPV``.
    """
    return _PLC_VERSIONS_INTRODUCED_IN[Language(ll)]


def plc_versions_available_in(ll: PlutusLedgerLanguage, pv: int) -> frozenset[PlcVersion]:
    """The Plutus Core versions a script of ledger language ``ll`` may use at ``pv``.

    Haskell: ``plcVersionsAvailableIn = collectUpTo . plcVersionsIntroducedIn``
    (Versions.hs:389-390). Used by ``mkTermToEvaluate`` (module 5.7).
    """
    return _collect_up_to(plc_versions_introduced_in(ll), pv)


# --- Constant bounds ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MaxBounds:
    """``data MaxBounds = MaxBounds {mbHeader :: Int, mbConstr :: Int}`` (Versions.hs:392-395).

    ``header`` bounds the universe tags of a constant's type (``checkConstant``
    against ``defaultUniSize``); ``constr`` bounds a ``constr`` term's tag
    (``checkConstr``). Both are applied by ``deserialiseScript`` (module 5.7).
    """

    header: int
    constr: int


_MAX_BOUNDS_UNBOUNDED = MaxBounds(header=INT_MAX_BOUND, constr=INT_MAX_BOUND)
_MAX_BOUNDS_VAN_ROSSEM = MaxBounds(header=32, constr=1024)


def max_bounds_by_pv(pv: int) -> MaxBounds:
    """The deserialisation bounds at protocol version ``pv``.

    Haskell: ``maxBoundsByPV`` (Versions.hs:397-401): ``header = 32`` and
    ``constr = 1024`` from ``vanRossemPV``; ``maxBound :: Int`` for both before.
    """
    return _MAX_BOUNDS_VAN_ROSSEM if pv >= van_rossem_pv else _MAX_BOUNDS_UNBOUNDED
