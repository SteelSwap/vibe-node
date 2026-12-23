"""A small base for adapters: a kind set plus three callables."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibe.tools.oracle.types import GoldenCase


@dataclass(frozen=True)
class Adapter:
    """A :class:`~vibe.tools.oracle.types.CodecAdapter` built from functions."""

    kinds: frozenset[str]
    dec: Callable[[GoldenCase], object]
    enc: Callable[[object, GoldenCase], bytes]
    hsh: Callable[[object], bytes | None] = lambda _v: None

    def decode(self, case: GoldenCase) -> object:
        """Decode the golden bytes with vibe's codec."""
        return self.dec(case)

    def encode(self, value: object, case: GoldenCase) -> bytes:
        """Encode ``value`` with vibe's codec."""
        return self.enc(value, case)

    def hash(self, value: object) -> bytes | None:
        """The value's hash from its original bytes, if it has one."""
        return self.hsh(value)
