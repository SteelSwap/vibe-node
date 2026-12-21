"""Plutus ``Data``: the generic data type scripts receive as datums, redeemers and contexts.

Contract module (rework plan §2.2, S5 row; §2.3 conflict #2). Mirrors
``PlutusCore.Data`` from plutus-core 1.71.0.0:
``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Data.hs``.

This is the *plutus-core* value type. The ledger's MemoBytes wrapper around it
(``Data era``, ``BinaryData``, ``Datum``; ``Cardano.Ledger.Plutus.Data``) is a
different type owned by serialization module 1.6
(``vibe.cardano.ledger.core.plutus.data``).

What is real here and what is a stub:

* The five constructors are real frozen value types. Equality and hashing are
  structural, as Haskell's derived ``Eq`` (Data.hs:48), and **iterative**: a
  script can hand us a ``Data`` nested hundreds of thousands deep, and a Python
  ``RecursionError`` there would be a consensus divergence (review PLU-6).
* :func:`encode_data` and :func:`decode_data` are stubs filled in by module 5.2
  (``m7.5.2-plutus-data``), which verifies them against Haskell's
  ``CBOR/DataStability.hs`` vectors and the ledger ``tx.cbor`` goldens.

Haskell's derived ``Ord`` is not part of this contract; no ledger rule orders
``Data`` values. 5.2 adds it if a consumer needs it.
"""

from __future__ import annotations

from dataclasses import dataclass

__haskell_api__ = "PlutusCore.Data"

__all__ = [
    "B",
    "Constr",
    "DATA_TYPES",
    "Data",
    "DataDecodeError",
    "I",
    "List",
    "Map",
    "decode_data",
    "encode_data",
]


def _data_eq(a: object, b: object) -> bool:
    """Structural equality of two ``Data`` trees, with an explicit stack.

    Haskell: the derived ``Eq Data`` instance (Data.hs:42-48).
    """
    stack: list[tuple[object, object]] = [(a, b)]
    while stack:
        x, y = stack.pop()
        if x is y:
            continue
        tx = type(x)
        if tx is not type(y):
            return False
        if tx is I or tx is B:
            if x.value != y.value:  # type: ignore[attr-defined]
                return False
        elif tx is Constr:
            if x.tag != y.tag or len(x.fields) != len(y.fields):  # type: ignore[attr-defined]
                return False
            stack.extend(zip(x.fields, y.fields))  # type: ignore[attr-defined]
        elif tx is List:
            if len(x.items) != len(y.items):  # type: ignore[attr-defined]
                return False
            stack.extend(zip(x.items, y.items))  # type: ignore[attr-defined]
        elif tx is Map:
            if len(x.entries) != len(y.entries):  # type: ignore[attr-defined]
                return False
            for (k1, v1), (k2, v2) in zip(x.entries, y.entries):  # type: ignore[attr-defined]
                stack.append((k1, k2))
                stack.append((v1, v2))
        else:
            return False
    return True


def _data_hash(root: object) -> int:
    """Hash consistent with :func:`_data_eq`, computed without recursion.

    The tree is flattened pre-order into tokens that carry each node's arity,
    so two trees give the same token tuple exactly when they are equal.
    """
    tokens: list[object] = []
    stack: list[object] = [root]
    while stack:
        node = stack.pop()
        t = type(node)
        if t is Constr:
            tokens += (0, node.tag, len(node.fields))  # type: ignore[attr-defined]
            stack.extend(node.fields)  # type: ignore[attr-defined]
        elif t is Map:
            tokens += (1, len(node.entries))  # type: ignore[attr-defined]
            for k, v in node.entries:  # type: ignore[attr-defined]
                stack.append(v)
                stack.append(k)
        elif t is List:
            tokens += (2, len(node.items))  # type: ignore[attr-defined]
            stack.extend(node.items)  # type: ignore[attr-defined]
        elif t is I:
            tokens += (3, node.value)  # type: ignore[attr-defined]
        else:
            tokens += (4, node.value)  # type: ignore[attr-defined]
    return hash(tuple(tokens))


class _DataNode:
    """Shared equality and hashing for the five ``Data`` constructors."""

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DATA_TYPES):
            return NotImplemented
        return _data_eq(self, other)

    def __ne__(self, other: object) -> bool:
        eq = self.__eq__(other)
        return eq if eq is NotImplemented else not eq

    def __hash__(self) -> int:
        return _data_hash(self)


@dataclass(frozen=True, slots=True, eq=False)
class Constr(_DataNode):
    """``Constr Integer [Data]``: constructor ``tag`` applied to ``fields`` (Data.hs:43).

    The type allows any integer; the CBOR decoder (5.2) bounds tags to
    ``0 .. 2^64-1`` exactly as ``decodeConstr`` does (Data.hs:286-330).
    """

    tag: int
    fields: tuple[Data, ...]


@dataclass(frozen=True, slots=True, eq=False)
class Map(_DataNode):
    """``Map [(Data, Data)]``: an association list (Data.hs:44).

    Order is significant and duplicate keys are kept, as in Haskell.
    """

    entries: tuple[tuple[Data, Data], ...]


@dataclass(frozen=True, slots=True, eq=False)
class List(_DataNode):
    """``List [Data]`` (Data.hs:45)."""

    items: tuple[Data, ...]


@dataclass(frozen=True, slots=True, eq=False)
class I(_DataNode):  # noqa: E742 - Haskell constructor name
    """``I Integer``: an arbitrary-precision integer (Data.hs:46)."""

    value: int


@dataclass(frozen=True, slots=True, eq=False)
class B(_DataNode):
    """``B ByteString`` (Data.hs:47)."""

    value: bytes


#: ``data Data = Constr | Map | List | I | B`` (Data.hs:42-47).
Data = Constr | Map | List | I | B

#: The constructor classes, for ``isinstance`` checks.
DATA_TYPES = (Constr, Map, List, I, B)


class DataDecodeError(ValueError):
    """``decodeData`` failed: the cborg ``DeserialiseFailure`` analogue.

    Haskell: ``PlutusCore.Data.decodeData`` fails in the cborg ``Decoder``
    monad (Data.hs:209-330).
    """


def encode_data(d: Data) -> bytes:
    """Encode ``d`` as plutus-core CBOR (``serialise`` of the ``Serialise Data`` instance).

    Haskell: ``PlutusCore.Data.encodeData`` (Data.hs:146-207): bignums above
    64 bits as tags 2/3, bytestrings longer than 64 bytes as indefinite
    64-byte chunks, constructor tags 121-127 / 1280-1400 / 102.

    Implemented by m7.5.2-plutus-data.
    """
    raise NotImplementedError("m7.5.2-plutus-data implements encode_data")


def decode_data(b: bytes) -> Data:
    """Decode plutus-core CBOR into ``Data``, rejecting trailing bytes.

    Haskell: ``PlutusCore.Data.decodeData`` (Data.hs:209-330), with the
    64-byte definite-bytestring bound (``decodeBoundedBytes``, :261) and the
    ``Word64`` constructor-tag bound. Raises :class:`DataDecodeError`.

    Implemented by m7.5.2-plutus-data.
    """
    raise NotImplementedError("m7.5.2-plutus-data implements decode_data")
