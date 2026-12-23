"""Haskell's gen-header, run live in the ledger-oracle image (m7.0.10c).

Needs Docker and the image, so ``oracle``: never in CI, skipped without the
image or with an unpinned one (failing under ``--require-oracles``). A dev
build runs with ``VIBE_LEDGER_ORACLE_IMAGE=<tag>`` and
``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1``.

What Haskell itself says (``infra/ledger-oracle/README.md``, "Header
generator (gen-header)"): ``validate`` calls every sample ``generate`` made
``Valid`` (accepted for ``NoMutation``, else rejected with ``expectedError``'s
constructor); the client's re-encoding equals Haskell's own JSON byte for
byte and gets the same verdicts; a header with one KES-signature byte
flipped is rejected with ``InvalidKesSignatureOCERT``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator

import pytest

from vibe.tools.oracle import ledger
from vibe.tools.oracle.genheader import (
    MUTATIONS,
    GenHeader,
    Sample,
    encode_samples,
    parse_samples,
    parse_validation,
)

pytestmark = pytest.mark.oracle


@pytest.fixture(scope="module")
def client() -> Iterator[GenHeader]:
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        c = GenHeader()
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    try:
        c.version()
    except ledger.LedgerOracleError as e:
        pytest.skip(f"{ledger.DEFAULT_IMAGE} predates m7.0.10c (no gen-header): {e}")
    yield c


def test_version_is_the_11_2_4_plan(client: GenHeader) -> None:
    doc = client.version()
    assert doc["packages"]["ouroboros-consensus"] == "5.5.0.0"


def test_validate_accepts_every_generated_sample(client: GenHeader) -> None:
    raw = client.generate_raw(300)
    samples = parse_samples(raw)
    results = client.validate(samples)
    assert len(results) == 300
    bad = [(r.mutation, r.message) for r in results if not r.valid]
    assert not bad
    by = Counter(s.mutation for s in samples)
    assert by["NoMutation"] > 0 and len(by) >= 5, by
    # The client's re-encoding is Haskell's JSON byte for byte, and Haskell's
    # own JSON on stdin gives the same verdicts.
    assert encode_samples(samples) == raw
    out = client._docker("gen-header", "validate", stdin=raw)
    assert parse_validation(out, samples) == results


def test_flipped_kes_signature_is_rejected(client: GenHeader) -> None:
    samples = [s for s in client.generate(100) if s.mutation == "NoMutation"][:3]
    assert samples
    # The KES signature is the header's last field (Sum6KES: 448 bytes).
    flipped = [
        Sample(s.context, s.header[:-1] + bytes([s.header[-1] ^ 0x01]), s.mutation)
        for s in samples
    ]
    for r in client.validate(flipped):
        assert not r.valid and r.mutation == "NoMutation"
        assert r.message is not None and r.message.startswith("InvalidKesSignatureOCERT"), r


def test_every_mutation_constructor_is_drawn(client: GenHeader) -> None:
    seen: Counter[str] = Counter()
    for _ in range(5):
        seen.update(s.mutation for s in client.generate(200))
        if set(seen) == set(MUTATIONS):
            break
    assert set(seen) == set(MUTATIONS), seen
