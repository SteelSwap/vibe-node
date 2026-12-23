"""The one era index (m7.3.2) against the live cardano-node 11.2.4 decoders.

The ledger oracle (infra/ledger-oracle) runs the hard fork combinator's own
codecs (``decodeDiskHfcBlock``, ``decodeNodeToNode``, ``decodeNodeToClient``)
and reports the era index Haskell read (``eraIndexToInt . eraIndexFromNS``).
These tests check vibe's converters
(``vibe.cardano.consensus.hardfork.cardano.eras``) against those answers:

* every disk, N2N and N2C golden: the era index Haskell decodes is the one
  vibe reads from the same bytes;
* every disk tag 0..255 on a block: Haskell fails with
  ``DecoderErrorUnknownTag "CardanoBlock"`` exactly where
  ``era_index_of_block_tag`` raises ``UnknownBlockTag``, and wherever Haskell
  accepts, the era index is vibe's;
* every ``NS`` index 0..255 on a header: Haskell fails with ``decodeNS:
  invalid index`` exactly where ``era_name`` (the whole ``CardanoEras`` list)
  has no entry, and where it accepts, the index is vibe's (Dijkstra, index
  7, is decoded by Haskell and is ``UnsupportedEra`` in vibe's repair
  target);
* the ``WrongEra`` goldens: Haskell's decoded value names the eras that vibe's
  ``era_name`` gives for the indices in the bytes.

They need the oracle image (``vibe-node/ledger-oracle:11.2.4``), so they are
marked ``oracle`` and never run in CI.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ERA_NAMES,
    UnknownBlockTag,
    UnsupportedEra,
    era_index_of_block_tag,
    era_name,
    era_of_index,
)
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

pytestmark = pytest.mark.oracle

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLDEN / "disk"
N2N = GOLDEN / "CardanoNodeToNodeVersion2"
N2C = GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    if not DISK.is_dir():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    with SubprocessLedgerOracle() as o:
        yield o


def _uint(n: int) -> bytes:
    """CBOR head of an unsigned integer (major type 0)."""
    if n < 24:
        return bytes([n])
    if n < 256:
        return bytes([0x18, n])
    raise ValueError(n)


def _uint_len(first: int) -> int:
    return 1 if first < 0x18 else 2


def _replace_first_item(envelope: bytes, n: int) -> bytes:
    """``envelope`` is ``[x, rest]`` (``0x82`` + uint ``x`` + rest): put ``n`` in place of ``x``."""
    assert envelope[0] == 0x82
    return b"\x82" + _uint(n) + envelope[1 + _uint_len(envelope[1]) :]


def _vibe_tag_index(data: bytes) -> int:
    """The era index vibe reads from a disk block's ``[tag, …]``."""
    assert data[0] == 0x82 and data[1] < 0x18
    return era_index_of_block_tag(data[1])[0]


def _vibe_ns_index(data: bytes) -> int:
    """The ``CardanoEras`` index of an ``NS`` ``[index, …]`` (checked against ``era_name``)."""
    assert data[0] == 0x82 and data[1] < 0x18
    era_name(data[1])
    return data[1]


def _strip_tag24(data: bytes) -> bytes:
    """The payload of ``tag24(bytes)``."""
    assert data[:2] == b"\xd8\x18"
    info = data[2] & 0x1F
    start = 3 if info < 24 else 3 + (1 << (info - 24))
    return data[start:]


def _goldens(directory: Path, prefix: str) -> list[Path]:
    return sorted(directory.glob(f"{prefix}_*")) if directory.is_dir() else []


# --- every golden ---------------------------------------------------------------

CASES = (
    [("disk-block", p, _vibe_tag_index) for p in _goldens(DISK, "Block")]
    + [
        ("n2n-block", p, lambda d: _vibe_tag_index(_strip_tag24(d)))
        for p in _goldens(N2N, "Block")
    ]
    + [("n2n-header", p, _vibe_ns_index) for p in _goldens(N2N, "Header")]
    + [("gentx", p, _vibe_ns_index) for p in _goldens(N2N, "GenTx")]
    + [("n2c-gentx", p, _vibe_ns_index) for p in _goldens(N2C, "GenTx")]
    + [
        ("n2c-apply-tx-err", p, lambda d: _vibe_ns_index(d[1:]))
        for p in _goldens(N2C, "ApplyTxErr")
        if "WrongEra" not in p.name
    ]
)


@pytest.mark.parametrize(
    ("kind", "path", "vibe_index"),
    CASES,
    ids=[f"{k}:{p.parent.name}/{p.name}" for k, p, _ in CASES],
)
def test_golden_era_index_matches_haskell(
    oracle: SubprocessLedgerOracle, kind: str, path: Path, vibe_index
) -> None:
    """Haskell decodes the golden and reads the era index vibe reads from it."""
    data = path.read_bytes()
    answer = oracle.decode_detailed(kind, data)  # type: ignore[arg-type]
    assert answer.ok, answer.error
    assert answer.era_index == vibe_index(data)
    assert era_name(answer.era_index).startswith(path.name.split("_")[1])


# --- disk tag sweep ---------------------------------------------------------------


def _tag_cases() -> list[tuple[str, int]]:
    blocks = [p.name for p in _goldens(DISK, "Block")]
    return [(name, tag) for name in blocks for tag in range(0, 256)]


def test_disk_tag_sweep_matches_haskell(oracle: SubprocessLedgerOracle) -> None:
    """Every disk tag on every era's golden block: unknown ⇔ unknown, accepted ⇔ same era."""
    mismatches = []
    accepted = set()
    for name, tag in _tag_cases():
        data = _replace_first_item((DISK / name).read_bytes(), tag)
        answer = oracle.decode_detailed("disk-block", data)
        haskell_unknown = not answer.ok and f"unknown tag {tag} while decoding CardanoBlock" in (
            answer.error or ""
        )
        try:
            vibe_index, _ = era_index_of_block_tag(tag)
            vibe_unknown = False
        except UnknownBlockTag:
            vibe_index, vibe_unknown = None, True
        if haskell_unknown != vibe_unknown:
            mismatches.append((name, tag, answer.error))
        elif answer.ok:
            accepted.add((name, tag))
            if answer.era_index != vibe_index:
                mismatches.append((name, tag, answer.era_index, vibe_index))
    assert not mismatches
    # Each era's golden is accepted under its own tag (and Haskell reports it).
    assert {t for _, t in accepted} >= set(range(2, 8))


# --- NS index sweep -----------------------------------------------------------------


def test_ns_index_sweep_matches_haskell(oracle: SubprocessLedgerOracle) -> None:
    """Every ``NS`` index on every era's golden header: invalid ⇔ outside ``ERA_NAMES``."""
    mismatches = []
    accepted = set()
    for path in _goldens(N2N, "Header"):
        golden = path.read_bytes()
        for index in range(0, 256):
            answer = oracle.decode_detailed("n2n-header", _replace_first_item(golden, index))
            haskell_invalid = not answer.ok and f"decodeNS: invalid index {index}" in (
                answer.error or ""
            )
            vibe_invalid = index >= len(ERA_NAMES)
            if haskell_invalid != vibe_invalid:
                mismatches.append((path.name, index, answer.error))
            elif answer.ok:
                accepted.add(index)
                if answer.era_index != index:
                    mismatches.append((path.name, index, answer.era_index))
    assert not mismatches
    assert accepted == set(range(len(ERA_NAMES)))
    with pytest.raises(UnsupportedEra):
        era_of_index(DIJKSTRA_ERA_INDEX)


# --- era mismatch names ---------------------------------------------------------------


@pytest.mark.parametrize("name", ["ApplyTxErr_WrongEraByron", "ApplyTxErr_WrongEraShelley"])
def test_wrong_era_names_match_haskell(oracle: SubprocessLedgerOracle, name: str) -> None:
    """``[[i, name], [j, name]]``: Haskell's decoded ``singleEraName`` s are ``era_name(i)``, ``era_name(j)``."""
    data = (N2C / name).read_bytes()
    answer = oracle.decode_detailed("n2c-apply-tx-err", data)
    assert answer.ok, answer.error
    assert answer.value_text is not None
    # data = 82 | 82 <i> <tstr name> | 82 <j> <tstr name>
    first_index = data[2]
    second_at = 3 + 1 + (data[3] & 0x1F)
    second_index = data[second_at + 1]
    names = [era_name(first_index), era_name(second_index)]
    for era in names:
        assert f'singleEraName = "{era}"' in answer.value_text
    assert answer.value_text.index(names[0]) < answer.value_text.index(names[1])
