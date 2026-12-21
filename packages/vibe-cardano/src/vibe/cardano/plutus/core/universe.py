"""The default universe of built-in Plutus types (``DefaultUni``) and its tag encoding.

Haskell: ``PlutusCore.Default.Universe``
(``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Default/Universe.hs``:
``DefaultUni`` at :137-151, ``defaultUniSize`` at :162-165, ``encodeUni`` and
``withDecodedUni`` at :1084-1122) and the kind-checked decoding in
``Universe.Core`` (``vendor/plutus/plutus-core/plutus-core/src/Universe/Core.hs``:
``decodeKindedUni`` :479-482, ``peelUniTag`` :489-492, ``checkStar`` :586-587,
``withApplicable`` :596-616), plutus-core 1.71.0.0.

A built-in type is either one of the thirteen atomic :class:`DefaultUni` tags or
a type application :class:`UniApply`. On chain a type is a list of 4-bit tags in
prefix order: ``encodeUni (DefaultUniApply f a) = 7 : encodeUni f ++ encodeUni a``.

Kinds. ``ProtoList`` and ``ProtoArray`` have kind ``* -> *`` and ``ProtoPair``
has kind ``* -> * -> *``; every other atom has kind ``*``. Every built-in type
constructor takes arguments of kind ``*``, so a kind is fully described by its
*arity* (the number of ``*`` arguments still missing): 0 is ``*``. Haskell does
this check with ``Typeable`` kind representations in ``withApplicable``;
:func:`kind_arity` is the same check written down for this closed universe.

The tag list is attacker-controlled (a script picks it), so decoding is
iterative: a type nested hundreds of thousands deep must not raise a Python
``RecursionError`` (review PLU-6).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

__all__ = [
    "CONSTANT_TAG_WIDTH",
    "DefaultUni",
    "Uni",
    "UniApply",
    "atom_by_name",
    "decode_kinded_uni",
    "default_uni_size",
    "encode_uni",
    "kind_arity",
    "pretty_uni",
    "uni_array",
    "uni_list",
    "uni_pair",
]

#: ``constantWidth = 4`` (PlutusCore/FlatInstances.hs:118-119): type tags are 4 bits.
CONSTANT_TAG_WIDTH = 4


class DefaultUni(IntEnum):
    """The atomic ``DefaultUni`` constructors, valued by their ``encodeUni`` tag (Universe.hs:1084-1097).

    Tag 7 is ``DefaultUniApply`` and is represented by :class:`UniApply`.
    """

    Integer = 0
    ByteString = 1
    String = 2
    Unit = 3
    Bool = 4
    ProtoList = 5
    ProtoPair = 6
    Data = 8
    BLS12_381_G1_Element = 9
    BLS12_381_G2_Element = 10
    BLS12_381_MlResult = 11
    ProtoArray = 12
    Value = 13


#: The ``DefaultUniApply`` tag (Universe.hs:1091).
APPLY_TAG = 7

_ATOM_BY_TAG = {u.value: u for u in DefaultUni}

#: Arity of each atom's kind: ``* -> *`` for list and array, ``* -> * -> *`` for pair.
_ATOM_ARITY = {u: 0 for u in DefaultUni} | {
    DefaultUni.ProtoList: 1,
    DefaultUni.ProtoArray: 1,
    DefaultUni.ProtoPair: 2,
}


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class UniApply:
    """``DefaultUniApply uniF uniA``: a built-in type constructor applied to an argument.

    Only well-kinded applications are ever built by the decoders here; the
    patterns Haskell names are ``DefaultUniList a`` = ``Apply ProtoList a``,
    ``DefaultUniArray a`` = ``Apply ProtoArray a`` and ``DefaultUniPair a b`` =
    ``Apply (Apply ProtoPair a) b`` (Universe.hs:155-160).
    """

    fun: Uni
    arg: Uni

    # A type can be nested as deeply as a script's size allows (5 bits a
    # level), so equality, hashing and repr go through the iterative tag list
    # instead of the dataclass's recursive defaults. The tag list determines
    # the type uniquely.
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, UniApply):
            return NotImplemented
        return self is other or encode_uni(self) == encode_uni(other)

    def __hash__(self) -> int:
        return hash(tuple(encode_uni(self)))

    def __repr__(self) -> str:
        return f"UniApply(tags={encode_uni(self)})"


#: A built-in type of the default universe.
Uni = DefaultUni | UniApply


def uni_list(elem: Uni) -> UniApply:
    """``DefaultUniList elem``."""
    return UniApply(DefaultUni.ProtoList, elem)


def uni_array(elem: Uni) -> UniApply:
    """``DefaultUniArray elem``."""
    return UniApply(DefaultUni.ProtoArray, elem)


def uni_pair(a: Uni, b: Uni) -> UniApply:
    """``DefaultUniPair a b``."""
    return UniApply(UniApply(DefaultUni.ProtoPair, a), b)


def kind_arity(uni: Uni) -> int:
    """The arity of ``uni``'s kind (0 for ``*``); assumes ``uni`` is well kinded.

    Every :class:`UniApply` built here is well kinded, so the arity is the
    head's arity minus the number of arguments along the spine.
    """
    applied = 0
    while isinstance(uni, UniApply):
        applied += 1
        uni = uni.fun
    return _ATOM_ARITY[uni] - applied


def encode_uni(uni: Uni) -> list[int]:
    """``encodeUni``: the prefix-order tag list of a type (Universe.hs:1084-1097).

    Iterative, so a deeply nested type cannot exhaust the Python stack.
    """
    tags: list[int] = []
    stack: list[Uni] = [uni]
    while stack:
        u = stack.pop()
        if isinstance(u, UniApply):
            tags.append(APPLY_TAG)
            stack.append(u.arg)
            stack.append(u.fun)
        else:
            tags.append(u.value)
    return tags


def default_uni_size(uni: Uni) -> int:
    """``defaultUniSize`` (Universe.hs:162-165): 1 per atom, ``size f + size a + 1`` per application.

    That is exactly the length of ``encodeUni uni``. ``deserialiseScript``'s
    ``checkConstant`` bounds it by ``mbHeader`` (module 5.7).
    """
    size = 0
    stack: list[Uni] = [uni]
    while stack:
        u = stack.pop()
        size += 1
        if isinstance(u, UniApply):
            stack.append(u.arg)
            stack.append(u.fun)
    return size


def decode_kinded_uni(tags: list[int]) -> tuple[Uni, int] | None:
    """``decodeKindedUni``: a well-kinded type and its kind arity, or ``None``.

    Haskell (Universe/Core.hs:479-482 with Universe.hs:1101-1122): peel tags in
    prefix order; tag 7 decodes a function type then an argument type and
    requires ``withApplicable`` to succeed (the function's kind is ``a -> b``
    and the argument has kind ``a``, here always ``*``); an unknown tag, a
    missing tag, a kind mismatch, or **any tag left over** gives ``Nothing``.
    The kind is not required to be ``*`` here; ``checkStar`` is the caller's
    job.

    Iterative: ``pending`` holds the application nodes still waiting for
    their function or argument.
    """
    pos = 0
    n = len(tags)
    # One entry per application still being decoded: ``None`` while its
    # function type is being decoded, then ``(function type, its arity)``
    # while its argument type is.
    pending: list[tuple[Uni, int] | None] = []
    while True:
        if pos >= n:
            return None  # peelUniTag on an empty list fails
        tag = tags[pos]
        pos += 1
        if tag == APPLY_TAG:
            pending.append(None)
            continue
        atom = _ATOM_BY_TAG.get(tag)
        if atom is None:
            return None  # `_ -> empty` (Universe.hs:1122)
        result: Uni = atom
        arity = _ATOM_ARITY[atom]
        # Unwind: feed the finished type to the innermost pending application.
        while pending:
            frame = pending[-1]
            if frame is None:
                pending[-1] = (result, arity)
                break
            pending.pop()
            fun, fun_arity = frame
            # withApplicable: the function must still expect an argument and
            # the argument must have kind * (every domain here is *).
            if fun_arity < 1 or arity != 0:
                return None
            result = UniApply(fun, result)
            arity = fun_arity - 1
        else:
            if pos != n:
                return None  # `(x, []) <- runDecodeUniM ...`: no tags may remain
            return result, arity


_ATOM_NAMES = {
    DefaultUni.Integer: "integer",
    DefaultUni.ByteString: "bytestring",
    DefaultUni.String: "string",
    DefaultUni.Unit: "unit",
    DefaultUni.Bool: "bool",
    DefaultUni.ProtoList: "list",
    DefaultUni.ProtoPair: "pair",
    DefaultUni.ProtoArray: "array",
    DefaultUni.Data: "data",
    DefaultUni.BLS12_381_G1_Element: "bls12_381_G1_element",
    DefaultUni.BLS12_381_G2_Element: "bls12_381_G2_element",
    DefaultUni.BLS12_381_MlResult: "bls12_381_mlresult",
    DefaultUni.Value: "value",
}


def atom_by_name(name: str) -> DefaultUni | None:
    """The atomic type with textual name ``name`` (``defaultUni``, PlutusCore/Parser/Type.hs:135-158)."""
    for atom, atom_name in _ATOM_NAMES.items():
        if atom_name == name:
            return atom
    return None


def pretty_uni(uni: Uni) -> str:
    """Render a type as the textual syntax does: ``integer``, ``(list integer)``, ``(pair a b)``.

    Haskell: ``PrettyBy`` for ``DefaultUni`` (Universe.hs:337-352). Test and
    diagnostic support only; it uses the stack for nesting, so it is not for
    attacker-controlled depth.
    """
    if isinstance(uni, UniApply):
        head = uni
        args: list[Uni] = []
        while isinstance(head, UniApply):
            args.append(head.arg)
            head = head.fun
        args.reverse()
        return "(" + " ".join([_ATOM_NAMES[head], *(pretty_uni(a) for a in args)]) + ")"
    return _ATOM_NAMES[uni]
