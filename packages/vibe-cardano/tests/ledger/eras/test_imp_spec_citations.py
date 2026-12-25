"""The Imp-spec transcriptions of m7.4.10 cite the right lines of the pinned Haskell.

Each transcribed case's docstring names the ``it`` block it copies as ``XSpec.hs:a-b``
(cardano-ledger at the pin of ``vendor/cardano-ledger``, 8af7a3a9). This test reads the
vendored spec and checks every such citation:

* a test's citation starts on the ``it`` (or ``disableInConformanceIt``) line of one
  case and ends inside that case, before the next one starts;
* a helper's citation (the Haskell name in double backticks before it) covers that
  name;
* an untranscribed case in a module docstring (its quoted title before the citation)
  starts on the line holding that title.

A missing vendor checkout is an error, not a skip: run
``git submodule update --init vendor/cardano-ledger``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[5]
LEDGER = ROOT / "vendor/cardano-ledger"
HERE = Path(__file__).resolve().parent

#: transcription file -> the spec it cites by bare ``XSpec.hs`` name.
FILES = {
    HERE / "conway/test_deleg_spec_imp.py": (
        "eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/DelegSpec.hs"
    ),
    HERE / "shelley/test_deleg_spec_imp.py": (
        "eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/DelegSpec.hs"
    ),
    HERE / "shelley/test_pool_spec_imp.py": (
        "eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/PoolSpec.hs"
    ),
}

CITE = re.compile(r"(?P<path>(?:eras/[\w/]+/)?)(?P<file>\w+Spec\.hs):(?P<a>\d+)(?:-(?P<b>\d+))?")
CASE = re.compile(r"^\s*(it|disableInConformanceIt)\b")
BOUNDARY = re.compile(r"^\s*(it|disableInConformanceIt|describe|where)\b|^\S")


def _haskell(rel: str) -> list[str]:
    path = LEDGER / rel
    assert path.is_file(), (
        f"{rel} is missing: run `git submodule update --init vendor/cardano-ledger`"
    )
    return path.read_text().splitlines()


def _case_end(lines: list[str], a: int) -> int:
    """The last line (1-based) of the case starting at line ``a``."""
    i = a  # 0-based index of the line after ``a``
    while i < len(lines) and not BOUNDARY.match(lines[i]):
        i += 1
    while i > a and not lines[i - 1].strip():
        i -= 1
    return i


def _title(lines: list[str], a: int) -> str:
    """The quoted title of the case starting at line ``a`` (it may be on the next line)."""
    m = re.search(r'"([^"]+)"', lines[a - 1] + " " + lines[a])
    return m[1] if m else ""


def _overlap(title: str, test_name: str) -> float:
    """The share of the title's words that the test's name spells."""
    words = set(re.findall(r"[a-z0-9]+", title.lower()))
    return len(words & set(test_name.lower().split("_"))) / max(len(words), 1)


def _citations(py: Path, default: str) -> list[tuple[str, str, str, int, int, str]]:
    """``(where, kind, context, a, b, file)`` for each ``XSpec.hs`` citation in ``py``."""
    tree = ast.parse(py.read_text())
    out: list[tuple[str, str, str, int, int, str]] = []
    docs = [("module", ast.get_docstring(tree) or "")]
    docs += [
        (n.name, ast.get_docstring(n) or "") for n in tree.body if isinstance(n, ast.FunctionDef)
    ]
    for owner, doc in docs:
        flat = " ".join(doc.split())
        for m in CITE.finditer(flat):
            rel = m["path"] + m["file"] if m["path"] else default
            if Path(rel).name != m["file"]:
                continue  # another spec, cited by bare name (not ours to check)
            a, b = int(m["a"]), int(m["b"] or m["a"])
            before = flat[: m.start()]
            if owner == "module":
                title = re.findall(r'"([^"]+)"', before)
                kind, ctx = "title", title[-1] if title else ""
            elif owner.startswith("test_"):
                kind, ctx = "case", owner
            else:
                name = re.findall(r"``(\w+)``", before)
                kind, ctx = "helper", name[-1] if name else ""
            out.append((f"{py.name}:{owner}", kind, ctx, a, b, rel))
    return out


@pytest.mark.parametrize("py", list(FILES), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_imp_citations_name_the_cited_haskell_case(py: Path) -> None:
    problems: list[str] = []
    cites = _citations(py, FILES[py])
    for where, kind, ctx, a, b, rel in cites:
        lines = _haskell(rel)
        if not 1 <= a <= b <= len(lines):
            problems.append(f"{where}: bad range {a}-{b}")
            continue
        if kind == "case":
            if not CASE.match(lines[a - 1]):
                problems.append(f"{where}: line {a} is not an `it`: {lines[a - 1].strip()!r}")
            elif _overlap(_title(lines, a), ctx) < 0.6:
                problems.append(f"{where}: cites {_title(lines, a)!r}")
            elif b > _case_end(lines, a):
                problems.append(f"{where}: {a}-{b} runs past the case's end {_case_end(lines, a)}")
        elif kind == "helper":
            if not re.search(rf"\b{re.escape(ctx)}\b", "\n".join(lines[a - 1 : b])):
                problems.append(f"{where}: {ctx!r} not in {a}-{b}")
        elif ctx.strip() not in " ".join(x.strip() for x in lines[a - 1 : a + 1]):
            problems.append(f"{where}: {ctx!r} not at line {a}")
    assert not problems, "\n".join(problems)
    assert cites, "no citations found"
