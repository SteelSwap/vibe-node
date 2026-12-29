"""``vibe.tools.testing.lazy_jsonl``: light parametrize values for JSONL vector rows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.tools.testing import lazy_jsonl

pytestmark = pytest.mark.unit

ROWS = [
    {"era": "shelley", "group": "probe", "name": "base", "case": 0, "haskell": {"ok": True}},
    {"era": "mary", "group": "mutation", "case": 1, "haskell": {"ok": False}},
    {"era": "babbage", "group": "probe", "name": "ünïcode", "case": 2, "haskell": {"ok": True}},
]


def _write(tmp_path: Path, rows: list[dict], *, blank: bool = True) -> Path:
    lines = [json.dumps(r, ensure_ascii=False) for r in rows]
    if blank:
        lines.insert(1, "")
    path = tmp_path / "rows.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _row_id(r: object) -> str:
    return f"{r['era']}:{r['name'] if r['group'] != 'mutation' else 'case' + str(r['case'])}"  # type: ignore[index]


def test_each_ref_loads_its_own_row(tmp_path: Path) -> None:
    path = _write(tmp_path, ROWS)
    refs = lazy_jsonl.index(path, ("era", "group", "name", "case"))
    want = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
    assert [r.load() for r in refs] == want == ROWS
    assert [r.line for r in refs] == [0, 2, 3]  # the empty line is skipped


def test_ids_from_refs_are_the_ids_from_rows(tmp_path: Path) -> None:
    refs = lazy_jsonl.index(_write(tmp_path, ROWS), ("era", "group", "name", "case"))
    assert [_row_id(r) for r in refs] == [_row_id(r) for r in ROWS]
    assert [_row_id(r) for r in refs] == ["shelley:base", "mary:case1", "babbage:ünïcode"]


def test_a_load_is_a_fresh_parse(tmp_path: Path) -> None:
    ref = lazy_jsonl.index(_write(tmp_path, ROWS), ("case",))[0]
    first = ref.load()
    first["haskell"]["ok"] = False
    assert ref.load() == ROWS[0]
    assert ref.load() is not ref.load()


def test_fields_absent_or_not_indexed_are_key_errors(tmp_path: Path) -> None:
    refs = lazy_jsonl.index(_write(tmp_path, ROWS), ("era", "name"))
    assert refs[0]["name"] == "base"
    with pytest.raises(KeyError):
        refs[1]["name"]  # the mutation row has no name
    assert refs[1].get("name", "-") == "-"
    with pytest.raises(KeyError, match="not an indexed field"):
        refs[0]["case"]
    assert "rows.jsonl:3" in repr(refs[1])


def test_where_keeps_rows_in_file_order(tmp_path: Path) -> None:
    refs = lazy_jsonl.index(_write(tmp_path, ROWS), ("case",), where=lambda r: r["haskell"]["ok"])
    assert [r["case"] for r in refs] == [0, 2]
    assert [r.load() for r in refs] == [ROWS[0], ROWS[2]]


def test_a_changed_file_fails_the_load(tmp_path: Path) -> None:
    path = _write(tmp_path, ROWS, blank=False)
    refs = lazy_jsonl.index(path, ("case",))
    # Same bytes per line, another case number: the line parses, to another row.
    _write(tmp_path, [{**ROWS[0], "case": 9}, *ROWS[1:]], blank=False)
    with pytest.raises(ValueError, match="changed since it was indexed"):
        refs[0].load()
    assert refs[1].load() == ROWS[1]


def test_a_missing_file_fails(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        lazy_jsonl.index(tmp_path / "absent.jsonl", ("case",))
