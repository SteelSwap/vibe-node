"""Shared helpers of the golden-corpus tests (m7.0.4): repo root, manifest, file access.

Importing :mod:`golden_adapters` here registers every system's
:class:`~vibe.tools.oracle.types.CodecAdapter` once per pytest process
(workers included).
"""

from __future__ import annotations

import os
from pathlib import Path

import golden_adapters  # noqa: F401  (registers the adapters)
import pytest

from vibe.tools.conformance.golden import UNREAD, describe, load_manifest

REPO = Path(__file__).resolve().parents[3]
MANIFEST = load_manifest(REPO)


def case_ids(prefixes: tuple[str, ...] | None = None, exclude: tuple[str, ...] = ()) -> list[str]:
    """Manifest case ids, optionally filtered by case-id prefix."""
    return [
        c
        for c in MANIFEST
        if (prefixes is None or c.split("/", 1)[0] in prefixes)
        and c.split("/", 1)[0] not in exclude
    ]


def require_file(case_id: str) -> Path:
    """The case's file; fails in CI and skips locally when the submodule is absent."""
    path = REPO / describe(case_id).path
    if not path.is_file():
        msg = f"golden {path.relative_to(REPO)} missing: git submodule update --init vendor/..."
        if os.environ.get("CI"):
            pytest.fail(msg)
        pytest.skip(msg)
    return path


CODEC_CASES = case_ids(exclude=("vrf", "bls"))
"""Cases checked by ``test_codec_goldens.py::test_golden``."""
CODEC_PARAMS = [
    pytest.param(c, id=c, marks=pytest.mark.no_haskell_check(reason=UNREAD[c]))
    if c in UNREAD
    else pytest.param(c, id=c)
    for c in CODEC_CASES
]
"""``CODEC_CASES`` as parameters: an unread case (no Haskell test reads it) carries
``no_haskell_check``, so the divergence plugin skips it with the reason."""
VRF_CASES = case_ids(("vrf",))
"""Cases checked by ``test_crypto_vectors.py::test_vrf_vector``."""
BLS_CASES = case_ids(("bls",))
"""Cases checked by ``test_crypto_vectors.py::test_bls_vector``."""
