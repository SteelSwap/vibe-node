"""The TPraos headers of the ouroboros-consensus goldens decode and re-encode byte for byte.

The goldens (vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden,
written by ``Test.Consensus.Shelley.Examples``) hold Shelley, Allegra, Mary
and Alonzo headers three ways: inside the N2N header envelope
``[era_index, #6.24(header)]`` (``cardano/CardanoNodeToNodeVersion2/Header_*``)
and as the first element of a block, on disk (``cardano/disk/Block_*``,
``[era_tag, block]``) and on N2C
(``cardano/QueryVersion3/CardanoNodeToClientVersion19/Block_*``, the disk
bytes in tag 24); the Shelley-only goldens add
``shelley/ShelleyNodeToNodeVersion1/Header`` (the header in tag 24) and
``shelley/disk/Block``. The envelopes are peeled here with a few lines of
CBOR; the envelope codecs themselves are module m7.1.7's.

For every golden header vibe must:

* decode it at the era's ``eraProtVerLow`` (Shelley 2, Allegra 3, Mary 4,
  Alonzo 5);
* build the identical bytes from the decoded value with :func:`mk_bheader`
  (``mkMemoized (pvMajor ...)``), i.e. vibe's encoder writes what Haskell's wrote;
* give a :func:`signable_representation` equal to the body bytes inside the
  header (Haskell serialised both with ``serialize'``);
* hash to the oracle's ``bhHash`` for the same bytes
  (``tpraos_header.oracle.jsonl``, ``golden_*/canonical``).

The golden ``HeaderHash_*`` files are ``mkDummyHash 0`` for every Shelley-based
era, not the hash of these headers, so they are not used here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version
from vibe.cardano.protocol.tpraos.header import (
    BHBODY_SIZE,
    bh_hash,
    decode_bheader,
    mk_bheader,
    signable_representation,
)

from . import header_corpus as hc

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLD = hc.REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
ORACLE = Path(__file__).parents[1] / "golden" / "tpraos_header.oracle.jsonl"
ORACLE_HASH = {
    json.loads(line)["cbor"]: json.loads(line)["hash"]
    for line in ORACLE.read_text().splitlines()
    if line and json.loads(line)["ok"]
}

ERAS = {"Shelley": 2, "Allegra": 3, "Mary": 4, "Alonzo": 5}  # disk tags (era index + 1)


def _golden(rel: str) -> bytes:
    path = GOLD / rel
    if not path.is_file():
        msg = f"golden {rel} missing: git submodule update --init vendor/ouroboros-consensus"
        if os.environ.get("CI"):
            pytest.fail(msg)
        pytest.skip(msg)
    return path.read_bytes()


def _tag24(raw: bytes) -> bytes:
    assert raw[:2] == b"\xd8\x18"
    return hc.unbstr(raw[2:])


def _n2n_header(era: str) -> bytes:
    outer = hc.items(_golden(f"cardano/CardanoNodeToNodeVersion2/Header_{era}"))
    assert hc.uint(outer[0]) == ERAS[era] - 1
    return _tag24(outer[1])


def _disk_block_header(raw: bytes, era: str) -> bytes:
    tag, block = hc.items(raw)
    assert hc.uint(tag) == ERAS[era]
    return hc.items(block)[0]


def _headers() -> list[tuple[str, str, bytes]]:
    out = []
    for era in ERAS:
        out.append((f"n2n/Header_{era}", era, _n2n_header(era)))
        out.append(
            (
                f"disk/Block_{era}",
                era,
                _disk_block_header(_golden(f"cardano/disk/Block_{era}"), era),
            )
        )
        n2c = _golden(f"cardano/QueryVersion3/CardanoNodeToClientVersion19/Block_{era}")
        out.append((f"n2c/Block_{era}", era, _disk_block_header(_tag24(n2c), era)))
    out.append(
        (
            "shelley/n2n/Header",
            "Shelley",
            _tag24(_golden("shelley/ShelleyNodeToNodeVersion1/Header")),
        )
    )
    out.append(("shelley/disk/Block", "Shelley", hc.items(_golden("shelley/disk/Block"))[0]))
    return out


IDS = [
    *[f"{w}/{e}" for e in ERAS for w in ("n2n", "disk", "n2c")],
    "shelley/n2n/Header",
    "shelley/disk/Block",
]


@pytest.fixture(scope="module")
def headers() -> list[tuple[str, str, bytes]]:
    return _headers()


@pytest.mark.parametrize("index", range(len(IDS)), ids=IDS)
def test_golden_header(headers: list[tuple[str, str, bytes]], index: int) -> None:
    _name, era, raw = headers[index]
    h = decode_full(ERA_PROT_VER_LOW[era], "BHeader", decode_bheader, raw)
    # vibe's encoder writes Haskell's bytes for the same value.
    built = mk_bheader(h.body, h.sig)
    assert built.memo.original_bytes == raw
    assert built == h
    # The KES message is the body as Haskell serialised it inside the header.
    body_raw, _sig = hc.items(raw)
    assert len(hc.items(body_raw)) == BHBODY_SIZE
    assert signable_representation(h.body) == body_raw
    assert bh_hash(h).hex() == ORACLE_HASH[raw.hex()]


def test_goldens_agree_across_envelopes(headers: list[tuple[str, str, bytes]]) -> None:
    """The N2N, disk and N2C goldens carry the same header per era."""
    for era in ERAS:
        assert len({raw for _n, e, raw in headers if e == era and "shelley/" not in _n}) == 1
    shelley = {raw for n, _e, raw in headers if n.endswith("Shelley") or n.startswith("shelley/")}
    assert len(shelley) == 1


def test_golden_header_fields(headers: list[tuple[str, str, bytes]]) -> None:
    """The decoded fields are the example block's (``Test.Cardano.Ledger.Shelley.Examples``)."""
    h = decode_full(Version(5), "BHeader", decode_bheader, headers[9][2])
    b = h.body
    assert (b.block_no, b.slot_no) == (3, 9)
    assert b.prev_hash is not None and len(b.prev_hash) == 32
    assert len(h.sig) == 448
    assert b.ocert.n == 0 and b.ocert.kes_period == 0
    assert len(b.eta.proof) == len(b.leader.proof) == 80
