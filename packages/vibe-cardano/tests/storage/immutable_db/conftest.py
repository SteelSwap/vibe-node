"""Run the ImmutableDB tests with the chunk assertions on, as the
ouroboros-consensus test builds do (``cabal/asserts.cabal`` turns on the
``asserts`` flag that defines ``ENABLE_ASSERTIONS``, Chunks/Internal.hs:254-291).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from vibe.cardano.storage.immutable_db import chunks


@pytest.fixture(autouse=True, scope="package")
def _chunk_assertions_on() -> Iterator[None]:
    """Set :data:`chunks.ENABLE_ASSERTIONS` for this package's tests only."""
    saved = chunks.ENABLE_ASSERTIONS
    chunks.ENABLE_ASSERTIONS = True
    try:
        yield
    finally:
        chunks.ENABLE_ASSERTIONS = saved
