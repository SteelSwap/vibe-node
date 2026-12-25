"""``mkShelleyBlock``, ``getHeader``, ``blockMatchesHeader`` and ``verifyBlockIntegrity`` (m7.3.8c).

Haskell: ``Ouroboros.Consensus.Shelley.Ledger.Block`` (``mkShelleyBlock``
B:172-180, ``getHeader`` / ``blockMatchesHeader`` B:211-223) and
``Ouroboros.Consensus.Shelley.Ledger.Integrity.verifyBlockIntegrity``
(I:15-22), ouroboros-consensus 88ae3dbc.

Evidence:

* **Haskell-adopted chain**: the 892 Shelley-based blocks of the preview
  ImmutableDB fixture (432 Alonzo, TPraos; 460 Conway, Praos) an 11.2.4 node
  wrote. ChainSel adopted each, so Haskell's ``blockMatchesHeader`` and the
  KES check were true on all of them, and ``getHeader``'s hash is the one
  Haskell wrote in the secondary index.
* **Goldens**: ``disk/Block_*`` and the Alonzo ``block.cbor``. Their header
  names their body (``bhash`` is the body's ``hashBlockBody``), and the
  TPraos examples are signed with the example KES key at period 0, under the
  test globals' ``slotsPerKESPeriod = 20``
  (cardano-ledger-core testlib ``Test/Cardano/Ledger/Core/Utils.hs:42``).
  The Babbage and Conway examples' Praos header is the TPraos header
  translated field by field with the TPraos signature coerced
  (``translateHeader``, ouroboros-consensus
  ``unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:258-276``), so
  the signature is over a different body and Haskell's
  ``verifyHeaderIntegrity``, hence ``verifyBlockIntegrity``, is **false** on
  them; an 11.2.4 dev build of the oracle's ``verify_header_integrity`` op
  answered false for both.
* **Swapped bodies**: header N with body N+1 from that chain. Haskell's
  ``blockMatchesHeader`` compares the two hashes only, so the verdict is
  false whenever the bodies' hashes differ and true when they are equal (two
  empty bodies). The live Haskell verdict comes from the ``block_integrity``
  oracle op (``tests/conformance/consensus/test_block_integrity_oracle.py``).
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
from vibe.cardano.consensus.shelley.block import (
    ShelleyBlock,
    block_matches_header,
    get_header,
    header_block_no,
    header_slot,
    mk_shelley_block,
    p_header_body_hash,
    p_header_hash,
)
from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.alonzo.block_body import AlignedValidFlagsError
from vibe.cardano.protocol.praos.header import Header, mk_header
from vibe.cardano.protocol.tpraos.header import BHeader, mk_bheader
from vibe.cardano.serialization import cardano_block as cb

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
ALONZO_GOLDEN = REPO / "vendor/cardano-ledger/eras/alonzo/test-suite/golden"
IMMUTABLE = Path(__file__).resolve().parents[1] / "fixtures/haskell-db/preview/immutable"
BODY_VECTORS = Path(__file__).resolve().parents[1] / "ledger/eras/golden/block_body.oracle.jsonl"

#: Preview's ``slotsPerKESPeriod`` (shelley-genesis.json).
PREVIEW_SLOTS_PER_KES_PERIOD = 129600
#: ``slotsPerKESPeriod`` of the ledger's test globals (Core/Utils.hs:42).
TEST_SLOTS_PER_KES_PERIOD = 20

needs_goldens = pytest.mark.skipif(
    not DISK.is_dir() or not ALONZO_GOLDEN.is_dir(),
    reason="vendor/ouroboros-consensus or vendor/cardano-ledger is not checked out",
)


def _ledger_block(era: str, raw: bytes) -> lb.Block:
    return decode_full(lb.era_version(era), "Block", lambda d: lb.decode_block(d, era), raw)


def _goldens() -> list[tuple[str, str, bytes]]:
    out = []
    for era in lb.SHELLEY_BASED_ERAS:
        disk = decode_full(
            Version(0), "CardanoBlock", cb.decode_disk_block, (DISK / f"Block_{era}").read_bytes()
        )
        out.append((f"disk/Block_{era}", era, disk.raw))
    out.append(("alonzo/block.cbor", "Alonzo", (ALONZO_GOLDEN / "block.cbor").read_bytes()))
    return out


GOLDENS = _goldens() if DISK.is_dir() and ALONZO_GOLDEN.is_dir() else []


@pytest.fixture(scope="module")
def chain() -> list[tuple[str, str, ShelleyBlock, bytes]]:
    """Every Shelley-based fixture block: (id, era, block, the secondary index's header hash)."""
    out = []
    for chunk in sorted(IMMUTABLE.glob("*.chunk")):
        data = chunk.read_bytes()
        sec = chunk.with_suffix(".secondary").read_bytes()
        entries = [sec[i : i + 56] for i in range(0, len(sec), 56)]
        offs = [int.from_bytes(e[0:8]) for e in entries] + [len(data)]
        for i, e in enumerate(entries):
            disk = decode_full(
                Version(0), "CardanoBlock", cb.decode_disk_block, data[offs[i] : offs[i + 1]]
            )
            if disk.era_index == 0:
                continue
            era = ERA_NAMES[disk.era_index]
            out.append(
                (
                    f"{chunk.stem}/{i}",
                    era,
                    mk_shelley_block(_ledger_block(era, disk.raw)),
                    e[16:48],
                )
            )
    return out


# ---------------------------------------------------------------------------
# The Haskell-adopted chain
# ---------------------------------------------------------------------------


def test_adopted_blocks_match_their_headers_and_verify(chain: list) -> None:
    """Haskell adopted every block, so both checks are true; the hash is the secondary index's."""
    by_era: dict[str, int] = {}
    for i, era, blk, index_hash in chain:
        hdr = get_header(blk)
        assert blk.shelley_block_header_hash == hdr.shelley_header_hash == index_hash, i
        assert block_matches_header(hdr, blk), i
        assert verify_block_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, blk), i
        by_era[era] = by_era.get(era, 0) + 1
    assert by_era == {"Alonzo": 432, "Conway": 460}
    tpraos = [b for _i, e, b, _h in chain if e == "Alonzo"]
    assert all(isinstance(get_header(b).shelley_header_raw, BHeader) for b in tpraos)
    assert all(
        isinstance(get_header(b).shelley_header_raw, Header)
        for _i, e, b, _h in chain
        if e == "Conway"
    )


def test_get_header_reads_the_raw_header(chain: list) -> None:
    for _i, _era, blk, _h in chain[:5] + chain[-5:]:
        hdr = get_header(blk)
        raw = blk.shelley_block_raw.block_header
        assert hdr.shelley_header_raw is raw
        assert (header_slot(hdr), header_block_no(hdr)) == (raw.body.slot_no, raw.body.block_no)
        assert p_header_body_hash(raw) == raw.body.body_hash
        assert p_header_hash(raw) == blk.shelley_block_header_hash


def _swapped(a: ShelleyBlock, b: ShelleyBlock) -> ShelleyBlock:
    """Header of ``a`` (its cached hash too) with the body of ``b``."""
    raw = lb.Block(a.shelley_block_raw.block_header, b.shelley_block_raw.block_body)
    return mk_shelley_block(raw)


def test_swapped_bodies_do_not_match(chain: list) -> None:
    """Header N with body N+1: false when the bodies differ, true when their hashes are equal."""
    differ = same = 0
    for (_i, ea, a, _ha), (_j, eb, b, _hb) in zip(chain, chain[1:], strict=False):
        if ea != eb:
            continue
        blk = _swapped(a, b)
        hdr = get_header(blk)
        bodies_equal = lb.hash_block_body(a.shelley_block_raw.block_body) == lb.hash_block_body(
            b.shelley_block_raw.block_body
        )
        assert block_matches_header(hdr, blk) is bodies_equal
        assert verify_block_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, blk) is bodies_equal
        differ += not bodies_equal
        same += bodies_equal
    assert differ > 100 and same > 100


def test_a_bad_signature_fails_integrity_but_not_the_body_match(chain: list) -> None:
    """``verifyHeaderIntegrity`` is the first operand of ``&&``; the body still matches."""
    for _i, _era, blk, _h in (chain[0], chain[-1]):
        raw = blk.shelley_block_raw.block_header
        sig = bytearray(raw.sig)
        sig[0] ^= 0x01
        bad = (
            mk_bheader(raw.body, bytes(sig))
            if isinstance(raw, BHeader)
            else mk_header(raw.body, bytes(sig))
        )
        forged = mk_shelley_block(replace(blk.shelley_block_raw, block_header=bad))
        assert block_matches_header(get_header(forged), forged)
        assert not verify_block_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, forged)


def test_slots_per_kes_period_zero_raises(chain: list) -> None:
    with pytest.raises(ZeroDivisionError):
        verify_block_integrity(0, chain[0][2])


# ---------------------------------------------------------------------------
# Goldens
# ---------------------------------------------------------------------------


@needs_goldens
@pytest.mark.parametrize("case", GOLDENS, ids=[c[0] for c in GOLDENS])
def test_golden_block_matches_its_header(case: tuple[str, str, bytes]) -> None:
    _name, era, raw = case
    blk = mk_shelley_block(_ledger_block(era, raw))
    assert block_matches_header(get_header(blk), blk)
    assert blk.shelley_block_header_hash == p_header_hash(blk.shelley_block_raw.block_header)


@needs_goldens
@pytest.mark.parametrize("case", GOLDENS, ids=[c[0] for c in GOLDENS])
def test_golden_block_integrity_is_haskells(case: tuple[str, str, bytes]) -> None:
    """True for the TPraos examples; false for the Praos ones, whose signature is the TPraos body's."""
    _name, era, raw = case
    blk = mk_shelley_block(_ledger_block(era, raw))
    expected = era not in ("Babbage", "Conway")
    assert verify_block_integrity(TEST_SLOTS_PER_KES_PERIOD, blk) is expected


@needs_goldens
def test_golden_header_with_another_golden_body_does_not_match() -> None:
    """The Shelley example header over the Alonzo example's body (both non-empty)."""
    shelley = mk_shelley_block(_ledger_block("Shelley", GOLDENS[0][2]))
    alonzo = mk_shelley_block(_ledger_block("Alonzo", GOLDENS[-1][2]))
    blk = _swapped(shelley, alonzo)
    assert not block_matches_header(get_header(blk), blk)
    assert not verify_block_integrity(TEST_SLOTS_PER_KES_PERIOD, blk)


# ---------------------------------------------------------------------------
# A body Haskell cannot build: unsorted or repeated IsValid indices
# ---------------------------------------------------------------------------


@needs_goldens
def test_a_block_haskell_cannot_build_raises_instead_of_answering() -> None:
    """The oracle's exception rows: Haskell's block value is bottom, so no check answers.

    The frozen 11.2.4 verdicts (m7.1.12a, pinned image) give
    ``replicate takes a nonnegative integer argument`` for these bodies when
    the block is forced; ``ShelleyBlock``, ``SL.Block`` and ``abbTxs`` are
    strict (Shelley/Ledger/Block.hs:158-161, Cardano/Ledger/Block.hs:51-54,
    Alonzo/BlockBody/Internal.hs:80), so ``blockMatchesHeader`` and
    ``verifyBlockIntegrity`` never see a value. The controls build and match.
    """
    from vibe.tools.oracle.block_body_vectors import cases

    rows = {r["id"]: r for r in map(json.loads, BODY_VECTORS.read_text().splitlines())}
    corpus = {r["id"]: r for r in cases()}
    exceptions = [i for i, r in rows.items() if r["ok"] is None]
    assert len(exceptions) >= 6
    for rid in exceptions:
        assert "replicate takes a nonnegative integer argument" in rows[rid]["exception"]
        blk = _ledger_block(rows[rid]["era"], bytes.fromhex(corpus[rid]["cbor"]))
        with pytest.raises(AlignedValidFlagsError):
            mk_shelley_block(blk)
        control = rid.rsplit("/", 1)[0] + "/control"
        assert rows[control]["ok"] is True
        ok = mk_shelley_block(
            _ledger_block(rows[control]["era"], bytes.fromhex(corpus[control]["cbor"]))
        )
        assert block_matches_header(get_header(ok), ok)
