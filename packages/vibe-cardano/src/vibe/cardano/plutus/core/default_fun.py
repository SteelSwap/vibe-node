"""The default set of Plutus builtin functions (``DefaultFun``) and their flat tags.

Haskell: the ``DefaultFun`` data type and its ``Flat`` instance in
``PlutusCore.Default.Builtins``
(``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Default/Builtins.hs``:
the type at :91-235, ``Pretty`` at :239-240, ``builtinTagWidth`` and
``instance Flat DefaultFun`` at :2574-2797), plutus-core 1.71.0.0.

This module holds only the names and the on-chain tags. The meanings
(``toBuiltinMeaning`` per semantics variant) belong to module 5.5a
(``vibe.cardano.plutus.core.builtins``); availability per ledger language and
protocol version (``builtinsAvailableIn``) belongs to 5.3/5.7.

**All 106 tags decode**, including the batch-7 builtins (``MultiIndexArray`` …
``DropPolicies``, tags 101-105) that no protocol version enables yet: the flat
decoder accepts them as names, exactly as ``decode`` does at :2694-2799, and
``deserialiseScript``'s ``checkBuiltin`` (module 5.7) rejects them by
availability. Tags 106-127 fail to decode.

The enum value is the flat tag. Haskell's derived ``Ord``/``Enum`` follow the
*declaration* order, which differs from the tag order (for example
``Bls12_381_G1_hashToGroup`` is declared before ``Bls12_381_G1_compress`` but
has the larger tag); nothing on the decode path depends on that order.
"""

from __future__ import annotations

from enum import IntEnum

__all__ = ["BUILTIN_TAG_WIDTH", "DefaultFun", "builtin_by_name"]

#: ``builtinTagWidth = 7`` (Builtins.hs:2574-2575): builtin tags are 7 bits.
BUILTIN_TAG_WIDTH = 7


class DefaultFun(IntEnum):
    """``data DefaultFun`` with each constructor's flat tag as its value (Builtins.hs:2584-2691)."""

    # Batch 1 (Alonzo).
    AddInteger = 0
    SubtractInteger = 1
    MultiplyInteger = 2
    DivideInteger = 3
    QuotientInteger = 4
    RemainderInteger = 5
    ModInteger = 6
    EqualsInteger = 7
    LessThanInteger = 8
    LessThanEqualsInteger = 9
    AppendByteString = 10
    ConsByteString = 11
    SliceByteString = 12
    LengthOfByteString = 13
    IndexByteString = 14
    EqualsByteString = 15
    LessThanByteString = 16
    LessThanEqualsByteString = 17
    Sha2_256 = 18
    Sha3_256 = 19
    Blake2b_256 = 20
    VerifyEd25519Signature = 21
    AppendString = 22
    EqualsString = 23
    EncodeUtf8 = 24
    DecodeUtf8 = 25
    IfThenElse = 26
    ChooseUnit = 27
    Trace = 28
    FstPair = 29
    SndPair = 30
    ChooseList = 31
    MkCons = 32
    HeadList = 33
    TailList = 34
    NullList = 35
    ChooseData = 36
    ConstrData = 37
    MapData = 38
    ListData = 39
    IData = 40
    BData = 41
    UnConstrData = 42
    UnMapData = 43
    UnListData = 44
    UnIData = 45
    UnBData = 46
    EqualsData = 47
    MkPairData = 48
    MkNilData = 49
    MkNilPairData = 50
    # Batch 2 (Vasil).
    SerialiseData = 51
    # Batch 3 (Valentine).
    VerifyEcdsaSecp256k1Signature = 52
    VerifySchnorrSecp256k1Signature = 53
    # Batch 4 (Chang).
    Bls12_381_G1_add = 54
    Bls12_381_G1_neg = 55
    Bls12_381_G1_scalarMul = 56
    Bls12_381_G1_equal = 57
    Bls12_381_G1_compress = 58
    Bls12_381_G1_uncompress = 59
    Bls12_381_G1_hashToGroup = 60
    Bls12_381_G2_add = 61
    Bls12_381_G2_neg = 62
    Bls12_381_G2_scalarMul = 63
    Bls12_381_G2_equal = 64
    Bls12_381_G2_compress = 65
    Bls12_381_G2_uncompress = 66
    Bls12_381_G2_hashToGroup = 67
    Bls12_381_millerLoop = 68
    Bls12_381_mulMlResult = 69
    Bls12_381_finalVerify = 70
    Keccak_256 = 71
    Blake2b_224 = 72
    IntegerToByteString = 73
    ByteStringToInteger = 74
    # Batch 5 (Plomin).
    AndByteString = 75
    OrByteString = 76
    XorByteString = 77
    ComplementByteString = 78
    ReadBit = 79
    WriteBits = 80
    ReplicateByte = 81
    ShiftByteString = 82
    RotateByteString = 83
    CountSetBits = 84
    FindFirstSetBit = 85
    Ripemd_160 = 86
    # Batch 6 (van Rossem, PV 11).
    ExpModInteger = 87
    DropList = 88
    LengthOfArray = 89
    ListToArray = 90
    IndexArray = 91
    Bls12_381_G1_multiScalarMul = 92
    Bls12_381_G2_multiScalarMul = 93
    InsertCoin = 94
    LookupCoin = 95
    UnionValue = 96
    ValueContains = 97
    ValueData = 98
    UnValueData = 99
    ScaleValue = 100
    # Batch 7 (not available at any protocol version in 1.71; decoded as names only).
    MultiIndexArray = 101
    Policies = 102
    AssetCount = 103
    KeepPolicies = 104
    DropPolicies = 105

    @property
    def pretty_name(self) -> str:
        """The textual name: ``lowerInitialChar (show fun)`` (Builtins.hs:239-240)."""
        name = self.name
        return name[0].lower() + name[1:]


_BY_NAME = {fun.pretty_name: fun for fun in DefaultFun}


def builtin_by_name(name: str) -> DefaultFun | None:
    """Look a builtin up by its textual name (``cachedBuiltin``, PlutusCore/Parser/Builtin.hs:41-42)."""
    return _BY_NAME.get(name)
