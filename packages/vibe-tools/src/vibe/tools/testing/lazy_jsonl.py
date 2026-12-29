"""Parametrize over the rows of a JSONL vector file without keeping the rows.

Every pytest-xdist worker collects the whole suite and keeps every parametrize value
for the session. A module that parses a vector file at import and parametrizes over
the row dicts therefore holds the whole file, decoded, on every worker, though each
row is only read by the one test that runs it.

:func:`index` reads the file once at collection and keeps, per row, only a
:class:`RowRef`: the file, the line's byte offset and length, and the few fields the
test ids are built from. A test calls :meth:`RowRef.load` and gets a fresh
``json.loads`` of its own line, so no test can see another test's edits, and the row
is freed when the test ends. The ids are unchanged: an ``ids=`` function reads the
same fields from the RowRef (``ref["era"]``) that it read from the row.

Plain (uncompressed) JSONL only: one JSON value per line. Empty lines are skipped,
as ``[json.loads(x) for x in text.splitlines() if x]`` skips them.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

__all__ = ["RowRef", "index"]

_MISSING: Any = object()


class RowRef:
    """One line of a JSONL file: where it is, and the fields indexed from it."""

    __slots__ = ("keys", "length", "line", "offset", "path", "values")

    def __init__(
        self,
        path: Path,
        line: int,
        offset: int,
        length: int,
        keys: tuple[str, ...],
        values: tuple[Any, ...],
    ) -> None:
        self.path = path
        self.line = line  #: 0-based line number in the file
        self.offset = offset
        self.length = length
        self.keys = keys
        self.values = values

    def __getitem__(self, key: str) -> Any:
        """An indexed field, as ``row[key]`` gives it (``KeyError`` if not indexed or absent)."""
        try:
            value = self.values[self.keys.index(key)]
        except ValueError:
            raise KeyError(f"{key!r} is not an indexed field of {self!r}") from None
        if value is _MISSING:
            raise KeyError(key)
        return value

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def load(self) -> Any:
        """The row: a fresh ``json.loads`` of this line.

        The indexed fields must still be the row's, so a file changed under the index
        fails here rather than giving a test another row.
        """
        with self.path.open("rb") as f:
            f.seek(self.offset)
            raw = f.read(self.length)
        row = json.loads(raw.decode("utf-8"))
        have = tuple(row.get(k, _MISSING) for k in self.keys)
        if have != self.values:
            raise ValueError(f"{self!r} changed since it was indexed: {have!r}")
        return row

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{k}={v!r}" for k, v in zip(self.keys, self.values, strict=True) if v is not _MISSING
        )
        return f"RowRef({self.path.name}:{self.line + 1}, {fields})"


def index(
    path: Path | str,
    keys: Sequence[str],
    where: Callable[[Any], bool] | None = None,
) -> list[RowRef]:
    """A :class:`RowRef` per row of ``path`` that ``where`` keeps, in file order.

    ``keys`` names the fields kept on each RowRef (those the test ids, or a filter
    applied later, read). Each row is parsed once here and dropped.
    """
    path = Path(path)
    keys = tuple(keys)
    out: list[RowRef] = []
    offset = 0
    with path.open("rb") as f:
        for n, line in enumerate(f):
            if line.rstrip(b"\r\n"):
                row = json.loads(line.decode("utf-8"))
                if where is None or where(row):
                    values = tuple(row.get(k, _MISSING) for k in keys)
                    out.append(RowRef(path, n, offset, len(line), keys, values))
            offset += len(line)
    return out
