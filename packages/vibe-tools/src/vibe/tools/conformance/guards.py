"""Existence guards on committed evidence in the test trees (M7.0.15b, VNODE-750).

A test that reads frozen Haskell evidence behind an existence check skips (or
yields an empty parameter list, or loops over nothing) once the file goes, so
a deletion turns into a green run. The M7.0.15b audit removed such guards by
hand; this module finds them again so the evidence gate
(``tests/conformance/test_evidence_gate.py``) fails when one comes back.

Guard
    An existence test (``p.exists()``, ``p.is_file()``, ``p.is_dir()``,
    ``os.path.exists/isfile/isdir(p)``, or a name bound to one, such as
    ``_CAPTURED = p.is_file()``) used as:

    * ``skip``: the test of an ``if`` whose branches skip (``pytest.skip``,
      ``pytest.xfail``, ``pytest.importorskip``) or, inside a ``test*``
      function, ``return`` or ``continue``;
    * ``empty``: the test of a conditional expression with an empty branch
      (``... if p.exists() else []``, ``{}``, ``()``, ``None``, ``""``...);
    * ``skipif``: the condition of a ``pytest.mark.skipif``;
    * ``filter``: a comprehension filter over a fixed list of paths
      (``[f for f in NAMES if (D / f).exists()]``). A type filter of a
      directory listing (``[p for p in D.glob("*") if p.is_file()]``) is not
      a guard: a listing holds only files that exist.

Place
    The repository path the guard tests, found by constant-folding the
    module's ``pathlib`` expressions: ``Path(__file__)``, ``.parent``,
    ``.parents[n]``, ``.resolve()``, ``/`` with constant text, ``joinpath``,
    names bound in the function or the module, names imported from another
    module of the repository (a few levels deep), a function's parameter as
    its callers in the module pass it (and its default and ``parametrize``
    values), and a loop or comprehension variable as an item under what it
    iterates. A part that cannot be folded (an f-string field, a call) keeps
    the known prefix as "something under this directory".

In scope
    A guard is a finding when one of its places is under the evidence roots
    (:func:`vibe.tools.conformance.provenance.in_evidence_roots`) and holds
    committed data: a tracked file, or a directory with tracked files under
    it. Evidence not committed yet is the business of ``require_frozen`` and
    the ``pending_evidence`` marker, which fail once the file exists; vendored
    goldens (a submodule may be absent, as in the devnet-tests image), live
    oracles and platform checks are out of scope.

Haskell analogue: a golden test in the Haskell repositories reads its file
unconditionally (``goldenVsString`` and ``cborAnnGoldenSpec`` fail on a
missing golden), so there is nothing to port; this is the gate's own check.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath

from vibe.tools.conformance import provenance as prov

__all__ = ["Guard", "Place", "evidence_guards", "find_guards", "in_scope", "test_files"]

_EXISTS = frozenset({"exists", "is_file", "is_dir"})
_OS_EXISTS = frozenset({"exists", "isfile", "isdir"})
_SKIPS = frozenset({"skip", "xfail", "importorskip"})
_LISTING = frozenset({"glob", "rglob", "iterdir", "walk"})
_PATH_TYPES = frozenset({"Path", "PurePosixPath", "PosixPath", "PurePath"})
_EMPTY_CALLS = frozenset({"list", "dict", "set", "tuple", "frozenset", "str"})
_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)
_TMP_FIXTURES = frozenset({"tmp_path", "tmpdir", "tmp_path_factory", "tmpdir_factory"})
_TMP_CALLS = frozenset({"mkdtemp", "mktemp", "TemporaryDirectory", "gettempdir"})
_MAX_DEPTH = 4
_MAX_STEPS = 5000

type _Func = ast.FunctionDef | ast.AsyncFunctionDef
type _Scope = ast.Module | _Func


@dataclass(frozen=True, slots=True)
class Place:
    """A path a guard tests: ``path`` itself, or (``exact`` False) something under it."""

    path: PurePosixPath
    exact: bool


_TMP = Place(PurePosixPath("/", "<tmp>"), False)
"""A pytest or ``tempfile`` temporary directory: never committed data."""


@dataclass(frozen=True, slots=True)
class _Parents:
    """``p.parents`` of an exact place, waiting for its index."""

    of: Place


@dataclass(frozen=True, slots=True)
class _Prefix:
    """Text whose start is known (an f-string with a field not folded here)."""

    text: str


@dataclass(frozen=True, slots=True)
class _Items:
    """A literal sequence or mapping: the folded values of each element (or mapping value)."""

    elements: tuple[tuple[object, ...], ...]


@dataclass(frozen=True, slots=True)
class Guard:
    """One existence guard: where it is, how it guards, what it tests and the places found."""

    file: str
    line: int
    kind: str
    target: str
    places: tuple[Place, ...]

    @property
    def key(self) -> str:
        """``file::target``, the form an exception table names a guard by (no line numbers)."""
        return f"{self.file}::{self.target}"


def test_files(root: Path) -> list[Path]:
    """Every Python file of ``tests/`` and ``packages/*/tests`` (helpers and conftests too)."""
    trees = [root / "tests", *sorted(root.glob("packages/*/tests"))]
    return [p for tree in trees for p in sorted(tree.rglob("*.py"))]


@cache
def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), str(path))


@cache
def _module_file(root: Path, name: str, near: Path, level: int) -> Path | None:
    """The repository file an import names: relative to ``near`` for a relative import,
    else the nearest ancestor directory of ``near`` (the test trees' import roots) or
    a package's ``src``.
    """
    if level:
        base = near.parent
        for _ in range(level - 1):
            base = base.parent
        bases = [base]
    else:
        bases = [d for d in (near.parent, *near.parent.parents) if d == root or root in d.parents]
        bases += sorted(root.glob("packages/*/src"))
    rel = PurePosixPath(*name.split(".")) if name else None
    for base in bases:
        for cand in (
            base / f"{rel}.py" if rel else None,
            (base / rel if rel else base) / "__init__.py",
        ):
            if cand is not None and cand.is_file():
                return cand
    return None


def _own_nodes(scope: ast.AST) -> list[ast.AST]:
    """The nodes of ``scope`` itself: nested functions, classes and lambdas left out."""
    out: list[ast.AST] = []
    todo = list(ast.iter_child_nodes(scope))
    while todo:
        node = todo.pop()
        out.append(node)
        if not isinstance(node, (*_FUNCS, ast.ClassDef, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(node))
    return out


@cache
def _bindings(scope: ast.AST) -> Mapping[str, tuple[ast.expr, ...]]:
    """Name -> the expressions bound to it in ``scope`` (a loop variable as an item of
    its iterable, written ``*iterable``).
    """
    out: dict[str, list[ast.expr]] = {}
    for node in _own_nodes(scope):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    out.setdefault(t.id, []).append(node.value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and isinstance(
            node.target, ast.Name
        ):
            if node.value is not None:
                out.setdefault(node.target.id, []).append(node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            item = ast.Starred(node.iter)
            if isinstance(node.target, ast.Name):
                out.setdefault(node.target.id, []).append(item)
            elif isinstance(node.target, (ast.Tuple, ast.List)):
                for i, elt in enumerate(node.target.elts):
                    if isinstance(elt, ast.Name):
                        out.setdefault(elt.id, []).append(ast.Subscript(item, ast.Constant(i)))
    return {k: tuple(v) for k, v in out.items()}


@cache
def _imports(root: Path, path: Path) -> Mapping[str, tuple[Path, str | None]]:
    """Alias -> (the repository module it comes from, the attribute or None for the module)."""
    out: dict[str, tuple[Path, str | None]] = {}
    for node in _tree(path).body:
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                full = f"{node.module}.{a.name}" if node.module else a.name
                if (sub := _module_file(root, full, path, node.level)) is not None:
                    out[a.asname or a.name] = (sub, None)
                elif (mod := _module_file(root, node.module or "", path, node.level)) is not None:
                    out[a.asname or a.name] = (mod, a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.asname and (mod := _module_file(root, a.name, path, 0)) is not None:
                    out[a.asname] = (mod, None)
    return out


@cache
def _calls(path: Path) -> Mapping[str, tuple[tuple[ast.Call, _Scope], ...]]:
    """Function name -> its calls in the module, each with the scope it is made in."""
    out: dict[str, list[tuple[ast.Call, _Scope]]] = {}

    def visit(node: ast.AST, scope: _Scope) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name):
                out.setdefault(child.func.id, []).append((child, scope))
            visit(child, child if isinstance(child, _FUNCS) else scope)

    tree = _tree(path)
    visit(tree, tree)
    return {k: tuple(v) for k, v in out.items()}


def _join(left: object, right: object) -> Place | None:
    """``left / right``; an unknown ``right`` gives "something under ``left``", and a
    known start of it the directories it names.
    """
    if not isinstance(left, Place):
        return None
    if left.exact and isinstance(right, str):
        return Place(left.path / right, True)
    if left.exact and isinstance(right, _Prefix) and "/" in right.text:
        return Place(left.path / right.text.rsplit("/", 1)[0], False)
    return Place(left.path, False)


def _single(values: list[object]) -> object:
    return values[0] if len(values) == 1 else None


class _Resolver:
    """Constant-folds the ``pathlib`` expressions of one module."""

    def __init__(self, root: Path, path: Path, depth: int = 0) -> None:
        self.root = root
        self.path = path
        self.depth = depth
        self.steps = 0
        self.stack: set[tuple[int, str]] = set()

    def values(self, node: ast.expr, scope: _Scope) -> list[object]:
        """What ``node`` may be: text, a :class:`Place`, a module file (``Path``), or
        :class:`_Parents`. An empty list: nothing could be folded.
        """
        self.steps += 1
        if self.steps > _MAX_STEPS:
            return []
        v = self.values
        match node:
            case ast.Constant(value=str() as text):
                return [text]
            case ast.JoinedStr():
                text = ""
                for part in node.values:
                    got = v(part.value if isinstance(part, ast.FormattedValue) else part, scope)
                    if not isinstance(one := _single(got), str):
                        return [_Prefix(text)]  # the text up to a part not known here
                    text += one
                return [text]
            case ast.Starred(value=inner):  # an item of an iterable
                out: list[object] = []
                for it in v(inner, scope):
                    if isinstance(it, Place):
                        out.append(Place(it.path, False))
                    elif isinstance(it, _Items):
                        out += [x for e in it.elements for x in e]
                return out
            case ast.List(elts=elts) | ast.Tuple(elts=elts) | ast.Set(elts=elts):
                return [_Items(tuple(tuple(v(e, scope)) for e in elts))]
            case ast.Dict(values=values):
                return [_Items(tuple(tuple(v(e, scope)) for e in values))]
            case ast.DictComp(value=value) | ast.ListComp(elt=value) | ast.SetComp(elt=value):
                return [_Items((tuple(v(value, scope)),))]
            case ast.GeneratorExp(elt=value):
                return [_Items((tuple(v(value, scope)),))]
            case ast.Name(id=name):
                return self._name(name, scope)
            case ast.Attribute(value=base_node, attr=attr):
                out = []
                for base in v(base_node, scope):
                    if isinstance(base, Path) and self.depth < _MAX_DEPTH:
                        sub = _Resolver(self.root, base, self.depth + 1)
                        out += sub._name(attr, _tree(base))
                    elif isinstance(base, Place) and base.exact and attr == "parent":
                        out.append(Place(base.path.parent, True))
                    elif isinstance(base, Place) and base.exact and attr == "parents":
                        out.append(_Parents(base))
                return out
            case ast.Subscript(value=base_node, slice=index):
                out = []
                at = index.value if isinstance(index, ast.Constant) else None
                for base in v(base_node, scope):
                    if isinstance(base, _Parents) and isinstance(at, int):
                        if at < len(base.of.path.parents):
                            out.append(Place(base.of.path.parents[at], True))
                    elif isinstance(base, _Items):
                        picked = base.elements
                        if isinstance(at, int) and -len(picked) <= at < len(picked):
                            picked = (picked[at],)
                        out += [x for e in picked for x in e]
                    elif isinstance(base, Place):
                        out.append(Place(base.path, False))
                return out
            case ast.BinOp(left=left, op=ast.Div(), right=right):
                rights = v(right, scope)
                one = _single(rights)
                return [j for lv in v(left, scope) if (j := _join(lv, one)) is not None]
            case ast.IfExp(body=body, orelse=orelse):
                return v(body, scope) + v(orelse, scope)
            case ast.Call():
                return self._call(node, scope)
        return []

    def _call(self, node: ast.Call, scope: _Scope) -> list[object]:
        func = node.func
        if isinstance(func, ast.Name) and func.id in _PATH_TYPES and node.args:
            out: list[object] = []
            for first in self.values(node.args[0], scope):
                place: object = first
                if isinstance(first, str):
                    p = PurePosixPath(first)
                    place = Place(p if p.is_absolute() else PurePosixPath(self.root, p), True)
                for arg in node.args[1:]:
                    place = _join(place, _single(self.values(arg, scope)))
                if isinstance(place, Place):
                    out.append(place)
            return out
        if isinstance(func, ast.Name) and func.id in (
            "sorted",
            "list",
            "tuple",
            "reversed",
            "str",
        ):
            return self.values(node.args[0], scope) if node.args else []
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name in _TMP_CALLS:
            return [_TMP]
        if not isinstance(func, ast.Attribute):
            return []
        out = []
        for base in self.values(func.value, scope):
            if isinstance(base, _Items) and func.attr == "values":
                out.append(base)
            if not isinstance(base, Place):
                continue
            if func.attr in ("resolve", "absolute", "expanduser"):
                out.append(base)
            elif func.attr == "joinpath":
                place: Place | None = base
                for arg in node.args:
                    place = _join(place, _single(self.values(arg, scope)))
                if place is not None:
                    out.append(place)
            elif func.attr in ("with_suffix", "with_name", "with_stem"):
                out.append(Place(base.path.parent, False) if base.exact else base)
            elif func.attr in _LISTING:
                out.append(Place(base.path, False))
        return out

    def _name(self, name: str, scope: _Scope) -> list[object]:
        key = (id(scope), name)
        if key in self.stack:  # x = x / "a", or a parameter passed on to itself
            return []
        self.stack.add(key)
        try:
            return self._lookup(name, scope)
        finally:
            self.stack.discard(key)

    def _lookup(self, name: str, scope: _Scope) -> list[object]:
        if name == "__file__":
            return [Place(PurePosixPath(self.path), True)]
        if isinstance(scope, _FUNCS):
            local = _bindings(scope)
            if name in local:
                return [x for e in local[name] for x in self.values(e, scope)]
            if name in _TMP_FIXTURES and name in _params(scope):
                return [_TMP]
            if name in _params(scope):
                return self._param(scope, name)
        module = _tree(self.path)
        if name in (bound := _bindings(module)):
            return [x for e in bound[name] for x in self.values(e, module)]
        imports = _imports(self.root, self.path)
        if name in imports and self.depth < _MAX_DEPTH:
            path, attr = imports[name]
            if attr is None:
                return [path]
            return _Resolver(self.root, path, self.depth + 1)._name(attr, _tree(path))
        return []

    def _param(self, func: _Func, name: str) -> list[object]:
        """A parameter: its default, what the module's calls pass, its ``parametrize`` values."""
        positional = [a.arg for a in (*func.args.posonlyargs, *func.args.args)]
        defaults = dict(
            zip(positional[len(positional) - len(func.args.defaults) :], func.args.defaults)
        )
        defaults |= {
            a.arg: d for a, d in zip(func.args.kwonlyargs, func.args.kw_defaults) if d is not None
        }
        module = _tree(self.path)
        out = self.values(defaults[name], module) if name in defaults else []
        pos = positional.index(name) if name in positional else None
        for call, where in _calls(self.path).get(func.name, ()):
            arg = next((k.value for k in call.keywords if k.arg == name), None)
            if arg is None and pos is not None and pos < len(call.args):
                arg = call.args[pos]
            if arg is not None:
                out += self.values(arg, where)
        for dec in func.decorator_list:
            match dec:
                case ast.Call(
                    func=ast.Attribute(attr="parametrize"),
                    args=[ast.Constant(value=str() as names), values, *_],
                ) if name in [n.strip() for n in names.split(",")]:
                    out += self.values(ast.Starred(values), module)
        return out


def _params(func: _Func) -> set[str]:
    a = func.args
    return {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)}


def _exists_target(call: ast.Call) -> ast.expr | None:
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in _EXISTS and not call.args:
        return func.value
    if (
        isinstance(func, ast.Attribute)
        and func.attr in _OS_EXISTS
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "path"
        and call.args
    ):
        return call.args[0]
    return None


def _targets(
    expr: ast.AST, scope: _Scope, module: ast.Module, seen: frozenset[str] = frozenset()
) -> list[tuple[ast.expr, _Scope]]:
    """The paths ``expr`` tests for existence, with the scope to fold each in; a name
    bound to an existence test (``_CAPTURED = p.is_file()``) counts as that test.
    """
    out: list[tuple[ast.expr, _Scope]] = []
    for node in ast.walk(expr):
        if isinstance(node, ast.Call) and (t := _exists_target(node)) is not None:
            out.append((t, scope))
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in seen:
            for where in (scope, module) if scope is not module else (module,):
                bound = _bindings(where).get(node.id)
                if bound:
                    for value in bound:
                        if not _loop_item(value):
                            out += _targets(value, where, module, seen | {node.id})
                    break
    return out


def _loop_item(value: ast.expr) -> bool:
    """A loop or comprehension variable's binding (:func:`_bindings`): an item of data,
    not an existence test, even when the data came from a guarded read.
    """
    return isinstance(value, ast.Starred) or (
        isinstance(value, ast.Subscript) and isinstance(value.value, ast.Starred)
    )


def _is_empty(node: ast.expr) -> bool:
    match node:
        case ast.List(elts=elts) | ast.Tuple(elts=elts) | ast.Set(elts=elts):
            return all(_is_empty(e) for e in elts)
        case ast.Dict(keys=keys):
            return not keys
        case ast.Constant(value=value):
            return not value
        case ast.Call(func=ast.Name(id=name), args=[]):
            return name in _EMPTY_CALLS
    return False


def _skips(stmts: Iterable[ast.stmt], in_test: bool) -> bool:
    """The branch skips, or gives up: ``pytest.skip``/``xfail``/``importorskip``; a
    ``continue``; a ``return`` of nothing or of an empty value (in a ``test*``
    function, any ``return``).
    """
    for stmt in stmts:
        if isinstance(stmt, ast.Continue):
            return True
        if isinstance(stmt, ast.Return) and (
            in_test or stmt.value is None or _is_empty(stmt.value)
        ):
            return True
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                if name in _SKIPS:
                    return True
    return False


def _positive(test: ast.expr) -> bool:
    """``if p.exists():`` (or an ``and`` of such tests): the body runs only when it exists."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_positive(v) for v in test.values)
    return isinstance(test, ast.Call) and _exists_target(test) is not None


def _asserts(stmts: Iterable[ast.stmt]) -> bool:
    """The statements check something (an ``assert``): skipped silently when the file is gone."""
    return any(isinstance(n, ast.Assert) for s in stmts for n in ast.walk(s))


def _listing_filter(comp: ast.comprehension, target: ast.expr) -> bool:
    """``[p for p in D.glob(...) if p.is_file()]``: a type filter of a listing."""
    head = target
    while isinstance(head, (ast.Attribute, ast.Subscript, ast.BinOp, ast.Call)):
        if isinstance(head, ast.BinOp):
            head = head.left
        elif isinstance(head, ast.Call):
            head = head.func
        else:
            head = head.value
    if not (
        isinstance(head, ast.Name)
        and isinstance(comp.target, ast.Name)
        and head.id == comp.target.id
    ):
        return False
    return any(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _LISTING
        for n in ast.walk(comp.iter)
    )


def find_guards(root: Path, path: Path) -> list[Guard]:
    """Every existence guard in the Python file ``path`` (under ``root``), with its places."""
    text = path.read_text()
    if not any(f"{word}(" in text for word in (*_EXISTS, *_OS_EXISTS)):
        return []  # no existence test, so no guard (names are followed within the module)
    module = _tree(path)
    resolver = _Resolver(root, path)
    rel = path.relative_to(root).as_posix()
    out: list[Guard] = []

    def found(kind: str, line: int, targets: list[tuple[ast.expr, _Scope]]) -> None:
        for expr, scope in targets:
            resolver.steps = 0
            places = tuple(
                dict.fromkeys(p for p in resolver.values(expr, scope) if isinstance(p, Place))
            )
            out.append(Guard(rel, line, kind, ast.unparse(expr), places))

    def visit(node: ast.AST, scope: _Scope) -> None:
        in_test = isinstance(scope, _FUNCS) and scope.name.startswith("test")
        for child in ast.iter_child_nodes(node):
            match child:
                case ast.If(test=test, body=body, orelse=orelse) if _skips(
                    [*body, *orelse], in_test
                ) or (_positive(test) and not orelse and _asserts(body)):
                    found("skip", child.lineno, _targets(test, scope, module))
                case ast.IfExp(test=test, body=body, orelse=orelse) if _is_empty(
                    body
                ) or _is_empty(orelse):
                    found("empty", child.lineno, _targets(test, scope, module))
                case ast.Call(func=ast.Attribute(attr="skipif")):
                    conds = [
                        *child.args[:1],
                        *(k.value for k in child.keywords if k.arg == "condition"),
                    ]
                    found(
                        "skipif",
                        child.lineno,
                        [t for c in conds for t in _targets(c, scope, module)],
                    )
                case ast.comprehension(ifs=ifs):
                    targets = [t for c in ifs for t in _targets(c, scope, module)]
                    found(
                        "filter",
                        ifs[0].lineno if ifs else 0,
                        [t for t in targets if not _listing_filter(child, t[0])],
                    )
            visit(child, child if isinstance(child, _FUNCS) else scope)

    visit(module, module)
    return out


@cache
def _committed(root: Path) -> frozenset[str]:
    """Every tracked file of the test trees and every directory above one."""
    out: set[str] = set()
    for f in prov.tracked_files(root):
        p = PurePosixPath(f)
        out.add(f)
        out.update(str(d) for d in p.parents if str(d) != ".")
    return frozenset(out)


def in_scope(root: Path, place: Place) -> bool:
    """``place`` is under the evidence roots and holds committed data (a tracked file, or
    a directory with tracked files under it).
    """
    try:
        rel = place.path.relative_to(PurePosixPath(root)).as_posix()
    except ValueError:
        return False
    return prov.in_evidence_roots(rel) and rel in _committed(root)


def evidence_guards(root: Path, files: Iterable[Path] | None = None) -> Iterator[Guard]:
    """The guards of ``files`` (default: every test-tree file) that guard committed evidence."""
    for path in test_files(root) if files is None else files:
        for guard in find_guards(root, path):
            if any(in_scope(root, p) for p in guard.places):
                yield guard
