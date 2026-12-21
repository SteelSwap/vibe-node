"""Untyped Plutus Core terms and programs, with de Bruijn indices.

Haskell: ``UntypedPlutusCore.Core.Type``
(``vendor/plutus/plutus-core/untyped-plutus-core/src/UntypedPlutusCore/Core/Type.hs``:
``Term`` at :70-110, ``Program`` at :114-120) and ``PlutusCore.Version``
(``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Version.hs``:
``Version`` at :45-46, ``plcVersion100``/``plcVersion110`` at :58-66),
plutus-core 1.71.0.0.

On chain a script is a ``Program NamedDeBruijn DefaultUni DefaultFun ()``
whose names are fake (``FakeNamedDeBruijn``) and whose annotations are ``()``,
so here a variable is just its de Bruijn index and a lambda carries no binder:
the ``Flat (Binder DeBruijn)`` instance encodes nothing and always decodes
index 0 (PlutusCore/FlatInstances.hs:294-300). Index 1 is the innermost
binder; index 0, or an index larger than the number of enclosing lambdas, is a
free variable.

Constant values (``Some (ValueOf DefaultUni)``) are a :class:`Constant` holding
the type (:mod:`vibe.cardano.plutus.core.universe`) and a Python value:

=====================  =================================================
Type                   Python value
=====================  =================================================
``integer``            ``int``
``bytestring``         ``bytes``
``string``             ``str``
``unit``               ``()``
``bool``               ``bool``
``(list a)``           ``tuple`` of ``a`` values
``(array a)``          ``tuple`` of ``a`` values
``(pair a b)``         ``(a value, b value)``
``data``               :data:`vibe.cardano.plutus.core.data.Data`
``value``              :class:`vibe.cardano.plutus.core.value.Value`
BLS12-381 types        module 5.5b's element types (never decoded from flat)
=====================  =================================================

Terms can be nested as deep as a script's size allows, so equality, hashing,
``repr`` and the free-variable check here are all iterative (review PLU-6).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.plutus.core.default_fun import DefaultFun
from vibe.cardano.plutus.core.universe import Uni, UniApply

__all__ = [
    "PLC_VERSION_100",
    "PLC_VERSION_110",
    "Apply",
    "Builtin",
    "Case",
    "Constant",
    "Constr",
    "Delay",
    "Error",
    "Force",
    "FreeVariableError",
    "LamAbs",
    "Program",
    "Term",
    "Var",
    "Version",
    "check_closed",
    "constant_value_eq",
]


@dataclass(frozen=True, slots=True, order=True)
class Version:
    """``Version``: a Plutus Core language version, ordered lexicographically (Version.hs:45-50).

    The fields are ``Natural`` in Haskell: any non-negative integer decodes.
    """

    major: int
    minor: int
    patch: int

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


#: ``plcVersion100`` (Version.hs:58-60): the version without ``constr``/``case``.
PLC_VERSION_100 = Version(1, 0, 0)
#: ``plcVersion110`` (Version.hs:63-66): the version that adds ``constr`` and ``case``.
PLC_VERSION_110 = Version(1, 1, 0)


class Term:
    """Base class of the ten ``Term`` constructors (Type.hs:70-110).

    Equality is structural on de Bruijn terms, which is alpha-equivalence.
    """

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Term):
            return NotImplemented
        return _term_eq(self, other)

    def __ne__(self, other: object) -> bool:
        eq = self.__eq__(other)
        return eq if eq is NotImplemented else not eq

    def __hash__(self) -> int:
        return _term_hash(self)

    def __repr__(self) -> str:
        return _shallow_repr(self)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Var(Term):
    """``Var ann name``: a variable, as its de Bruijn index (1 = innermost binder)."""

    index: int


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class LamAbs(Term):
    """``LamAbs ann name body``: a lambda; the binder is implicit in de Bruijn form."""

    body: Term


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Apply(Term):
    """``Apply ann fun arg``."""

    fun: Term
    arg: Term


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Force(Term):
    """``Force ann term``."""

    term: Term


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Delay(Term):
    """``Delay ann term``."""

    term: Term


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Constant(Term):
    """``Constant ann (Some (ValueOf uni x))``: a constant ``value`` of built-in type ``uni``.

    ``uni`` always has kind ``*`` (``checkStar``). See the module docstring for
    the Python representation of each type.
    """

    uni: Uni
    value: object


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Builtin(Term):
    """``Builtin ann fun``: a builtin function."""

    fun: DefaultFun


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Error(Term):
    """``Error ann``: the error term."""


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Constr(Term):
    """``Constr ann !Word64 ![Term]``: constructor ``tag`` (0 .. 2^64-1) applied to ``fields``.

    Available from language version 1.1.0.
    """

    tag: int
    fields: tuple[Term, ...]


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Case(Term):
    """``Case ann scrutinee !(Vector Term)``: case on a constructor (or, from 1.71, a built-in value).

    Available from language version 1.1.0.
    """

    scrutinee: Term
    branches: tuple[Term, ...]


@dataclass(frozen=True, slots=True)
class Program:
    """``Program ann version term`` (Type.hs:114-120)."""

    version: Version
    term: Term


class FreeVariableError(ValueError):
    """``FreeVariableError``: a de Bruijn index with no binder (PlutusCore/DeBruijn/Internal.hs:250-262)."""

    def __init__(self, index: int) -> None:
        super().__init__(f"Free index: {index}")
        self.index = index


def check_closed(term: Term) -> None:
    """Raise :class:`FreeVariableError` if ``term`` has a free variable.

    Haskell: the ``FreeIndex`` failure of ``unDeBruijnTerm`` (DeBruijn/Internal.hs,
    ``getUnique`` with ``freeIndexThrow``), which is how the conformance runner
    and the ``uplc`` executable turn a decoded de Bruijn program into a named
    one (plutus-conformance ``decodeFlatProg``, Common.hs:562-575). On chain
    ``deserialiseScript`` does **not** run this check: a free variable there
    is only an evaluation failure (module 5.6).
    """
    stack: list[tuple[Term, int]] = [(term, 0)]
    while stack:
        t, depth = stack.pop()
        tt = type(t)
        if tt is Var:
            if not 1 <= t.index <= depth:  # type: ignore[attr-defined]
                raise FreeVariableError(t.index)  # type: ignore[attr-defined]
        elif tt is LamAbs:
            stack.append((t.body, depth + 1))  # type: ignore[attr-defined]
        elif tt is Apply:
            stack.append((t.arg, depth))  # type: ignore[attr-defined]
            stack.append((t.fun, depth))  # type: ignore[attr-defined]
        elif tt is Force or tt is Delay:
            stack.append((t.term, depth))  # type: ignore[attr-defined]
        elif tt is Constr:
            stack.extend((f, depth) for f in reversed(t.fields))  # type: ignore[attr-defined]
        elif tt is Case:
            stack.extend((b, depth) for b in reversed(t.branches))  # type: ignore[attr-defined]
            stack.append((t.scrutinee, depth))  # type: ignore[attr-defined]


# --- constant values ------------------------------------------------------------------


def constant_value_eq(uni: Uni, a: object, b: object) -> bool:
    """Equality of two values of type ``uni``, walking nested lists and pairs without recursion.

    Haskell compares constants with the universe's ``GEq``/``Eq`` instances;
    ``Data`` equality is the contract type's own (iterative) equality.
    """
    stack: list[tuple[Uni, object, object]] = [(uni, a, b)]
    while stack:
        u, x, y = stack.pop()
        if isinstance(u, UniApply):
            fun = u.fun
            if isinstance(fun, UniApply):  # (pair a b)
                if len(x) != 2 or len(y) != 2:  # type: ignore[arg-type]
                    return False
                stack.append((u.arg, x[1], y[1]))  # type: ignore[index]
                stack.append((fun.arg, x[0], y[0]))  # type: ignore[index]
            else:  # (list a) or (array a)
                if len(x) != len(y):  # type: ignore[arg-type]
                    return False
                stack.extend((u.arg, xi, yi) for xi, yi in zip(x, y))  # type: ignore[call-overload]
        elif type(x) is not type(y) or x != y:
            return False
    return True


def _constant_value_tokens(uni: Uni, value: object, out: list[object]) -> None:
    """Flatten a constant value into hashable tokens consistent with :func:`constant_value_eq`."""
    stack: list[tuple[Uni, object]] = [(uni, value)]
    while stack:
        u, x = stack.pop()
        if isinstance(u, UniApply):
            fun = u.fun
            if isinstance(fun, UniApply):
                stack.append((u.arg, x[1]))  # type: ignore[index]
                stack.append((fun.arg, x[0]))  # type: ignore[index]
            else:
                out.append(len(x))  # type: ignore[arg-type]
                stack.extend((u.arg, xi) for xi in reversed(x))  # type: ignore[call-overload]
        else:
            out.append(hash(x))


# --- term equality, hashing, repr ----------------------------------------------------


def _term_eq(a: Term, b: Term) -> bool:
    """Structural equality of two terms with an explicit stack."""
    stack: list[tuple[Term, Term]] = [(a, b)]
    while stack:
        x, y = stack.pop()
        if x is y:
            continue
        tx = type(x)
        if tx is not type(y):
            return False
        if tx is Var:
            if x.index != y.index:  # type: ignore[attr-defined]
                return False
        elif tx is Apply:
            stack.append((x.arg, y.arg))  # type: ignore[attr-defined]
            stack.append((x.fun, y.fun))  # type: ignore[attr-defined]
        elif tx is LamAbs:
            stack.append((x.body, y.body))  # type: ignore[attr-defined]
        elif tx is Force or tx is Delay:
            stack.append((x.term, y.term))  # type: ignore[attr-defined]
        elif tx is Constant:
            if x.uni != y.uni or not constant_value_eq(x.uni, x.value, y.value):  # type: ignore[attr-defined]
                return False
        elif tx is Builtin:
            if x.fun is not y.fun:  # type: ignore[attr-defined]
                return False
        elif tx is Constr:
            if x.tag != y.tag or len(x.fields) != len(y.fields):  # type: ignore[attr-defined]
                return False
            stack.extend(zip(x.fields, y.fields))  # type: ignore[attr-defined]
        elif tx is Case:
            if len(x.branches) != len(y.branches):  # type: ignore[attr-defined]
                return False
            stack.extend(zip(x.branches, y.branches))  # type: ignore[attr-defined]
            stack.append((x.scrutinee, y.scrutinee))  # type: ignore[attr-defined]
        elif tx is not Error:
            return False
    return True


_TAG = {Var: 0, Delay: 1, LamAbs: 2, Apply: 3, Constant: 4, Force: 5, Error: 6, Builtin: 7}
_TAG[Constr] = 8
_TAG[Case] = 9


def _term_hash(root: Term) -> int:
    """A hash consistent with :func:`_term_eq`, from a pre-order token walk."""
    tokens: list[object] = []
    stack: list[Term] = [root]
    while stack:
        t = stack.pop()
        tt = type(t)
        tokens.append(_TAG[tt])
        if tt is Var:
            tokens.append(t.index)  # type: ignore[attr-defined]
        elif tt is Apply:
            stack.append(t.arg)  # type: ignore[attr-defined]
            stack.append(t.fun)  # type: ignore[attr-defined]
        elif tt is LamAbs:
            stack.append(t.body)  # type: ignore[attr-defined]
        elif tt is Force or tt is Delay:
            stack.append(t.term)  # type: ignore[attr-defined]
        elif tt is Constant:
            tokens.append(t.uni)  # type: ignore[attr-defined]
            _constant_value_tokens(t.uni, t.value, tokens)  # type: ignore[attr-defined]
        elif tt is Builtin:
            tokens.append(int(t.fun))  # type: ignore[attr-defined]
        elif tt is Constr:
            tokens += (t.tag, len(t.fields))  # type: ignore[attr-defined]
            stack.extend(reversed(t.fields))  # type: ignore[attr-defined]
        elif tt is Case:
            tokens.append(len(t.branches))  # type: ignore[attr-defined]
            stack.extend(reversed(t.branches))  # type: ignore[attr-defined]
            stack.append(t.scrutinee)  # type: ignore[attr-defined]
    return hash(tuple(tokens))


def _shallow_repr(t: Term) -> str:
    """A one-level ``repr``: children are shown by constructor name only (never recursive)."""
    tt = type(t)
    name = tt.__name__
    if tt is Var:
        return f"Var({t.index})"  # type: ignore[attr-defined]
    if tt is Builtin:
        return f"Builtin({t.fun.name})"  # type: ignore[attr-defined]
    if tt is Constant:
        v = repr(t.value)  # type: ignore[attr-defined]
        if len(v) > 60:
            v = v[:57] + "..."
        return f"Constant({t.uni!r}, {v})"  # type: ignore[attr-defined]
    if tt is Error:
        return "Error()"
    if tt is Constr:
        return f"Constr({t.tag}, <{len(t.fields)} fields>)"  # type: ignore[attr-defined]
    if tt is Case:
        return f"Case(<{type(t.scrutinee).__name__}>, <{len(t.branches)} branches>)"  # type: ignore[attr-defined]
    if tt is Apply:
        return f"Apply(<{type(t.fun).__name__}>, <{type(t.arg).__name__}>)"  # type: ignore[attr-defined]
    if tt is LamAbs:
        return f"LamAbs(<{type(t.body).__name__}>)"  # type: ignore[attr-defined]
    return f"{name}(<{type(t.term).__name__}>)"  # type: ignore[attr-defined]
