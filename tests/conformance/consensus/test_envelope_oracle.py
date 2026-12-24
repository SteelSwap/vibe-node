"""The Praos envelope checks and ``verifyHeaderIntegrity`` against Haskell, live (m7.3.8b).

Needs Docker and a ledger-oracle image with the ``envelope_checks`` and
``verify_header_integrity`` ops (``LedgerOracle.Envelope``,
infra/ledger-oracle/README.md, "Envelope endpoints (m7.3.8b)"), so
``oracle``: never in CI. **No image carries these ops yet**: the source is on
this branch, and its image build waits in Elder's image order. Every test
here skips with that reason until the image exists and is pinned (or a dev
build runs with ``VIBE_LEDGER_ORACLE_IMAGE=<tag>`` and
``VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1``).

Envelope oracle requests: the first ``N`` Conway headers an 11.2.4 node wrote
(``packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable/30380``),
each asked

* ``envelope_checks`` with ``MaxMajorProtVer`` 11 and the ledger view
  ``(11, 0)``, 1100, 65536 (accepted); with ``max_header_size`` one below the
  header's byte length (``HeaderSizeTooLarge``); with ``max_body_size`` one
  below the claimed body size (``BlockSizeTooLarge``); with the ledger at
  ``(12, 0)`` (``ObsoleteNode``); with the ledger at ``(12, 0)`` and both
  limits 0 (the order: ``ObsoleteNode`` first); and the same header re-built
  with ``hbProtVer`` 12 on a ``(11, 0)`` ledger (accepted);
* ``verify_header_integrity`` with preview's 129600 slots per KES period, as
  it is, with one KES-signature byte flipped, and with ``hbBlockNo`` re-written
  as a non-minimal uint64 (the signature is over the re-encoded body);

plus every gen-header frozen sample (all seven mutations, 7,000 headers)
through ``verify_header_integrity`` with its context's slots per KES period.
vibe must give each the same verdict, constructor and fields.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import fields, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    MAX_VERSION,
    Version,
    decode_full_decoder,
)
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosLedgerView, mk_praos_params
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley.block import EnvelopeError, envelope_checks
from vibe.cardano.consensus.shelley.integrity import verify_header_integrity
from vibe.cardano.ledger.core.base_types import (
    PositiveUnitInterval,
    ProtVer,
    mk_active_slot_coeff,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.protocol.praos.header import Header, decode_header, header_size, mk_header
from vibe.tools.oracle import ledger

pytestmark = pytest.mark.oracle

ROOT = Path(__file__).resolve().parents[3]
CHUNK = ROOT / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable/30380"
N = 20
SLOTS_PER_KES_PERIOD = 129600
OPS = ("envelope_checks", "verify_header_integrity")
CONWAY_VERSION = ERA_PROT_VER_LOW["Conway"]


@pytest.fixture(scope="module")
def oracle() -> Iterator[ledger.SubprocessLedgerOracle]:
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        o = ledger.SubprocessLedgerOracle()
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    ops = o.version().get("ops", [])
    if not all(op in ops for op in OPS):  # type: ignore[operator]
        o.close()
        pytest.skip(
            f"{ledger.DEFAULT_IMAGE} has no {'/'.join(OPS)} op: the m7.3.8b oracle image is not built yet"
        )
    yield o
    o.close()


def _headers() -> list[Header]:
    data = CHUNK.with_suffix(".chunk").read_bytes()
    sec = CHUNK.with_suffix(".secondary").read_bytes()
    out = []
    for i in range(0, 56 * N, 56):
        e = sec[i : i + 56]
        start = int.from_bytes(e[0:8]) + int.from_bytes(e[8:10])
        raw = data[start : start + int.from_bytes(e[10:12])]
        out.append(decode_full(CONWAY_VERSION, "Header", decode_header, raw))
    return out


def _cfg(max_pv: int) -> PraosConfig:
    params = mk_praos_params(
        CardanoEra.CONWAY,
        slots_per_kes_period=SLOTS_PER_KES_PERIOD,
        active_slots_coeff=mk_active_slot_coeff(
            PositiveUnitInterval.bound_rational(Fraction(1, 20))
        ),
        security_param=432,
        max_kes_evolutions=62,
        max_major_pv=MaxMajorProtVer(Version(max_pv)),
    )
    return PraosConfig(params, fixed_epoch_info(86400, SlotLength(Fraction(1))))


def _vibe_envelope(
    h: Header, max_pv: int, pv: tuple[int, int], mh: int, mb: int
) -> dict[str, Any] | None:
    lv = PraosLedgerView(PoolDistr({}, unsafe_non_zero(Coin(1))), mh, mb, ProtVer(*pv))
    try:
        envelope_checks(_cfg(max_pv), lv, h)
    except EnvelopeError as e:
        return {"constructor": type(e).__name__, "fields": [getattr(e, f.name) for f in fields(e)]}
    return None


def _cases(h: Header) -> list[tuple[Header, int, tuple[int, int], int, int]]:
    size, body = header_size(h), h.body.body_size
    pv12 = mk_header(replace(h.body, prot_ver=ProtVer(12, 0)), h.sig)
    return [
        (h, 11, (11, 0), 1100, 65536),
        (h, 11, (11, 0), size - 1, 65536),
        (h, 11, (11, 0), 1100, body - 1),
        (h, 11, (12, 0), 1100, 65536),
        (h, 11, (12, 0), 0, 0),
        (pv12, 11, (11, 0), 1100, 65536),
    ]


def test_envelope_checks_agree_with_haskell(oracle: ledger.SubprocessLedgerOracle) -> None:
    wrong = []
    for h in _headers():
        for hdr, max_pv, pv, mh, mb in _cases(h):
            ans = oracle.request(
                {
                    "op": "envelope_checks",
                    "header": hdr.memo.original_bytes.hex(),
                    "header_version": CONWAY_VERSION,
                    "max_major_pv": max_pv,
                    "ledger_protocol_version": list(pv),
                    "max_header_size": mh,
                    "max_body_size": mb,
                }
            )
            assert ans["ok"], ans
            ours = _vibe_envelope(hdr, max_pv, pv, mh, mb)
            if ours != ans["error"]:
                wrong.append((pv, mh, mb, ans["error"], ours))
    assert not wrong, wrong[:5]


def _haskell_integrity(
    o: ledger.SubprocessLedgerOracle, h: Header, spkp: int, version: int
) -> bool:
    ans = o.request(
        {
            "op": "verify_header_integrity",
            "header": h.memo.original_bytes.hex(),
            "header_version": version,
            "slots_per_kes_period": spkp,
        }
    )
    assert ans["ok"], ans
    return bool(ans["valid"])


def test_header_integrity_agrees_with_haskell(oracle: ledger.SubprocessLedgerOracle) -> None:
    for h in _headers():
        sig = bytearray(h.sig)
        sig[0] ^= 0x01
        raw = h.memo.original_bytes
        assert raw[:3] == b"\x82\x8a\x1a"  # hbBlockNo a uint32
        # hbBlockNo as a non-minimal uint64: the original body bytes differ from
        # the re-encoding getSignableRepresentation signs.
        non_minimal = decode_full(
            CONWAY_VERSION, "Header", decode_header, raw[:2] + b"\x1b" + bytes(4) + raw[3:]
        )
        for hdr in (h, mk_header(h.body, bytes(sig)), non_minimal):
            haskell = _haskell_integrity(oracle, hdr, SLOTS_PER_KES_PERIOD, CONWAY_VERSION)
            assert verify_header_integrity(SLOTS_PER_KES_PERIOD, hdr) == haskell


def test_header_integrity_agrees_on_every_genheader_sample(
    oracle: ledger.SubprocessLedgerOracle,
) -> None:
    from vibe.tools.oracle.genheader_vectors import OUT_DIR, read_files, samples_from_files

    content, _ = read_files(OUT_DIR)
    wrong = []
    for i, s in enumerate(samples_from_files(content, "samples")):
        h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
        spkp = s.context.praos_slots_per_kes_period
        if verify_header_integrity(spkp, h) != _haskell_integrity(
            oracle, h, spkp, int(MAX_VERSION)
        ):
            wrong.append((i, s.mutation))
    assert not wrong, wrong[:5]
