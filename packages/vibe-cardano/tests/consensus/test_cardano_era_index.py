"""The one era index (m7.3.2) against the Haskell node's own golden files.

Every era number in vibe goes through
``vibe.cardano.consensus.hardfork.cardano.eras``. These tests read the
ouroboros-consensus Cardano goldens of cardano-node 11.2.4, written by
``Test.Util.Serialisation.Golden`` from ``Test.Consensus.Cardano.Examples``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/unstable-cardano-testlib/Test/Consensus/Cardano/Examples.hs),
and check that the era number in each one's bytes maps to the era its file
name gives. The file name is Haskell's own label: the era examples are
prefixed with ``singleEraName`` (``prefixWithEraName``, Examples.hs:128-133),
so the suffix is the era Haskell encoded.

* **Disk** (``disk/Block_*``): ``[tag, block]`` of ``encodeDiskHfcBlock``,
  tag 0 = Byron EBB, 1 = Byron main block, 2..7 = Shelley..Conway
  (Ouroboros/Consensus/Cardano/Node.hs:159-205).
* **N2N** (``CardanoNodeToNodeVersion2``): blocks are the disk encoding in
  CBOR-in-CBOR; headers, serialised headers, ``GenTx`` and ``GenTxId`` are an
  ``NS`` ``[era index, payload]``; a Byron header carries Byron's own
  ``[0 | 1, size]`` EBB/main sub-tag (HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs).
* **N2C** (``QueryVersion3/CardanoNodeToClientVersion19``): blocks as on N2N;
  ``QueryIfCurrent`` is ``[0, NS]``, ``QueryAnytime`` is ``[1, query, era
  index]`` (``Serialise EraIndex``, Abstract/SingleEraBlock.hs:178-184);
  ``ApplyTxErr`` is ``[NS]``; an era mismatch is ``[NS name, NS name]`` with
  Haskell's ``singleEraName`` (``encodeEitherMismatch``,
  Serialisation/Common.hs:534-563).

The live decoders that still read era tags (the legacy header decoder, the
ImmutableDB/VolatileDB adapter, the chain-sync header wrapper and the Mithril
tip reader) are run on the same goldens.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.term import Term, TermKind, decode_term
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_BLOCK_TAG,
    DIJKSTRA_ERA_INDEX,
    ERA_NAMES,
    ByronBlockNotSupported,
    CardanoEra,
    UnknownBlockTag,
    UnsupportedEra,
    block_tag_of_era,
    era_index_of_block_tag,
    era_name,
    era_of_block_tag,
    era_of_index,
)

pytestmark = pytest.mark.golden

REPO_ROOT = Path(__file__).resolve().parents[4]
GOLDEN = REPO_ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLDEN / "disk"
N2N = GOLDEN / "CardanoNodeToNodeVersion2"
N2C = GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"


def _goldens(directory: Path, prefix: str) -> list[Path]:
    if not directory.is_dir():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell goldens {directory}: check out submodules")
        return []
    return sorted(directory.glob(f"{prefix}_*"))


def _ids(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


def _term(data: bytes) -> Term:
    return decode_full(Version(9), "golden", decode_term, data)


def _items(t: Term) -> tuple[Term, ...]:
    assert t.kind in (TermKind.LIST, TermKind.LIST_I), t.kind
    return t.value  # type: ignore[return-value]


def _int(t: Term) -> int:
    assert t.kind in (TermKind.INT, TermKind.INTEGER), t.kind
    return t.value  # type: ignore[return-value]


def _unwrap24(t: Term) -> bytes:
    assert t.kind is TermKind.TAGGED, t.kind
    tag, inner = t.value  # type: ignore[misc]
    assert tag == 24 and inner.kind is TermKind.BYTES
    return inner.value  # type: ignore[no-any-return]


def _era_label(path: Path) -> tuple[str, bool | None]:
    """The era name and, for Byron blocks/headers, whether the golden is an EBB."""
    suffix = path.name.split("_", 1)[1]
    name = suffix.split("_", 1)[0]
    if name == "Byron" and "_" in suffix:
        return name, suffix.endswith("_EBB")
    return name, None


def _expect_era(index: int, name: str) -> None:
    """``index`` is Haskell's index of the era called ``name``, through the one index."""
    assert era_name(index) == name
    if index == DIJKSTRA_ERA_INDEX:
        with pytest.raises(UnsupportedEra):
            era_of_index(index)
    else:
        assert era_of_index(index).name == name.upper()


# --- converters: the whole numbering ------------------------------------------


def test_era_names_are_haskell_single_era_names() -> None:
    """``ERA_NAMES`` lists ``CardanoEras`` in order; ``CardanoEra`` is its first seven."""
    assert ERA_NAMES == (
        "Byron",
        "Shelley",
        "Allegra",
        "Mary",
        "Alonzo",
        "Babbage",
        "Conway",
        "Dijkstra",
    )
    assert [e.name for e in CardanoEra] == [n.upper() for n in ERA_NAMES[:-1]]
    assert len(ERA_NAMES) == DIJKSTRA_ERA_INDEX + 1
    with pytest.raises(ValueError):
        era_name(8)


def test_block_tags_round_trip_over_the_whole_tag_range() -> None:
    """Tags 0..8 are Byron EBB, Byron main, Shelley..Dijkstra; everything else is unknown."""
    for tag in range(256):
        if tag > DIJKSTRA_BLOCK_TAG:
            with pytest.raises(UnknownBlockTag):
                era_index_of_block_tag(tag)
            with pytest.raises(UnknownBlockTag):
                era_of_block_tag(tag)
            continue
        index, is_ebb = era_index_of_block_tag(tag)
        assert is_ebb == (tag == 0)
        assert index == max(tag - 1, 0)
        if tag == DIJKSTRA_BLOCK_TAG:
            with pytest.raises(UnsupportedEra):
                era_of_block_tag(tag)
            continue
        era, ebb = era_of_block_tag(tag)
        assert (int(era), ebb) == (index, is_ebb)
        assert block_tag_of_era(era, is_ebb=ebb) == tag
    for era in CardanoEra:
        if era is not CardanoEra.BYRON:
            with pytest.raises(ValueError):
                block_tag_of_era(era, is_ebb=True)


# --- disk ---------------------------------------------------------------------


@pytest.mark.parametrize("path", _goldens(DISK, "Block"), ids=_ids)
def test_disk_block_tag_is_the_golden_era(path: Path) -> None:
    """``[tag, block]``: the tag maps to the golden's era (and EBB-ness), and back."""
    name, ebb = _era_label(path)
    tag_term, _block = _items(_term(path.read_bytes()))
    tag = _int(tag_term)
    era, is_ebb = era_of_block_tag(tag)
    _expect_era(int(era), name)
    assert is_ebb == bool(ebb)
    assert block_tag_of_era(era, is_ebb=is_ebb) == tag


# --- node-to-node -------------------------------------------------------------


@pytest.mark.parametrize("path", _goldens(N2N, "Block") + _goldens(N2C, "Block"), ids=_ids)
def test_wire_block_is_the_disk_envelope_in_cbor_in_cbor(path: Path) -> None:
    """N2N and N2C blocks wrap the disk ``[tag, block]``; the tag is the golden's era."""
    name, ebb = _era_label(path)
    disk = _unwrap24(_term(path.read_bytes()))
    assert disk == (DISK / path.name).read_bytes()
    era, is_ebb = era_of_block_tag(_int(_items(_term(disk))[0]))
    _expect_era(int(era), name)
    assert is_ebb == bool(ebb)


@pytest.mark.parametrize(
    "path", _goldens(N2N, "Header") + _goldens(N2N, "SerialisedHeader"), ids=_ids
)
def test_n2n_header_ns_index_is_the_golden_era(path: Path) -> None:
    """Headers are an ``NS`` ``[era index, …]``; Byron's carries its own 0 = EBB / 1 = main tag."""
    name, ebb = _era_label(path)
    index_term, payload = _items(_term(path.read_bytes()))
    index = _int(index_term)
    _expect_era(index, name)
    if index == CardanoEra.BYRON:
        # Byron: [[0 | 1, size hint], tag24(header)], the sub-tag numbered as
        # the disk tags (decodeByronHeader / encodeByronHeader).
        ctxt, _ = _items(payload)
        sub_tag = _int(_items(ctxt)[0])
        assert era_of_block_tag(sub_tag) == (CardanoEra.BYRON, ebb)
    else:
        _unwrap24(payload)


@pytest.mark.parametrize(
    "path",
    _goldens(N2N, "GenTx")
    + _goldens(N2N, "GenTxId")
    + _goldens(N2C, "GenTx")
    + _goldens(N2C, "GenTxId"),
    ids=_ids,
)
def test_gentx_ns_index_is_the_golden_era(path: Path) -> None:
    """Transactions and their ids are an ``NS`` ``[era index, …]`` on N2N and N2C."""
    name, _ = _era_label(path)
    index_term, _payload = _items(_term(path.read_bytes()))
    _expect_era(_int(index_term), name)


# --- node-to-client -----------------------------------------------------------


def _shelley_era_queries() -> list[Path]:
    return [
        p
        for p in _goldens(N2C, "Query")
        if p.name.split("_")[1] in ERA_NAMES[1:] and len(p.name.split("_")) == 3
    ]


@pytest.mark.parametrize("path", _shelley_era_queries() + [N2C / "Query_Byron"], ids=_ids)
def test_query_if_current_era_index_is_the_golden_era(path: Path) -> None:
    """``BlockQuery`` ``QueryIfCurrent``: ``[0, [era index, query]]``."""
    name, _ = _era_label(path)
    if not path.is_file():
        pytest.skip("goldens not checked out")
    tag, ns = _items(_term(path.read_bytes()))
    assert _int(tag) == 0
    index_term, _query = _items(ns)
    _expect_era(_int(index_term), name)


@pytest.mark.parametrize(
    ("name", "era"),
    [("Query_AnytimeByron", CardanoEra.BYRON), ("Query_AnytimeShelley", CardanoEra.SHELLEY)],
)
def test_query_anytime_era_index(name: str, era: CardanoEra) -> None:
    """``QueryAnytime``: ``[1, query, era index]`` (``Serialise EraIndex`` = the index)."""
    path = N2C / name
    if not path.is_file():
        pytest.skip("goldens not checked out")
    tag, _query, index = _items(_term(path.read_bytes()))
    assert _int(tag) == 1
    assert era_of_index(_int(index)) is era


@pytest.mark.parametrize("path", _goldens(N2C, "ApplyTxErr"), ids=_ids)
def test_apply_tx_err_era_index(path: Path) -> None:
    """``ApplyTxErr``: ``[NS]`` from an era, or a ``WrongEra`` ``[NS name, NS name]``."""
    items = _items(_term(path.read_bytes()))
    if "WrongEra" in path.name:
        _check_mismatch(items)
        return
    name, _ = _era_label(path)
    (ns,) = items
    _expect_era(_int(_items(ns)[0]), name)


@pytest.mark.parametrize(
    "path", [N2C / "Result_EraMismatchByron", N2C / "Result_EraMismatchShelley"], ids=_ids
)
def test_era_mismatch_result_pairs_index_with_haskell_name(path: Path) -> None:
    """``Left MismatchEraInfo`` of a query result: ``[NS name, NS name]``."""
    if not path.is_file():
        pytest.skip("goldens not checked out")
    _check_mismatch(_items(_term(path.read_bytes())))


def _check_mismatch(items: tuple[Term, ...]) -> None:
    """Each side is ``[era index, singleEraName]``; the two eras differ (Byron vs Shelley)."""
    assert len(items) == 2
    seen = []
    for ns in items:
        index_term, name_term = _items(ns)
        assert name_term.kind is TermKind.STRING
        _expect_era(_int(index_term), name_term.value)  # type: ignore[arg-type]
        seen.append(_int(index_term))
    assert sorted(seen) == [CardanoEra.BYRON, CardanoEra.SHELLEY]


# --- the live decoders on the goldens ---------------------------------------------


@pytest.mark.parametrize("path", _goldens(DISK, "Block"), ids=_ids)
def test_storage_adapter_reads_the_golden_era(path: Path) -> None:
    """``decode_cardano_disk_block`` keeps the tag; Byron is the one era it cannot decode."""
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

    name, is_ebb = _era_label(path)
    data = path.read_bytes()
    if name == "Byron":
        with pytest.raises(ByronBlockNotSupported) as exc:
            decode_cardano_disk_block(data)
        assert exc.value.is_ebb is is_ebb  # tag 0 = EBB, 1 = main (Node.hs:194-196)
        return
    blk = decode_cardano_disk_block(data)
    _expect_era(era_index_of_block_tag(blk.header.disk_tag)[0], name)


@pytest.mark.parametrize("path", _goldens(DISK, "Block"), ids=_ids)
def test_legacy_header_decoder_reports_the_golden_era(path: Path) -> None:
    """``serialization.block.decode_block_header`` returns the ``CardanoEra`` of the golden."""
    from vibe.cardano.serialization.block import decode_block_header

    name, _ = _era_label(path)
    if name == "Byron":
        with pytest.raises(ByronBlockNotSupported):
            decode_block_header(path.read_bytes())
        return
    assert decode_block_header(path.read_bytes()).era.name == name.upper()


@pytest.mark.parametrize(
    "path", [p for p in _goldens(DISK, "Block") if "Byron" in p.name], ids=_ids
)
def test_legacy_body_decoder_refuses_byron_goldens(path: Path) -> None:
    """``decode_block_body`` stops at a Byron golden with the typed error, tag 0 an EBB."""
    from vibe.cardano.serialization.transaction import decode_block_body

    _, is_ebb = _era_label(path)
    with pytest.raises(ByronBlockNotSupported) as exc:
        decode_block_body(path.read_bytes())
    assert exc.value.is_ebb is is_ebb


def test_byron_error_keeps_the_not_implemented_paths() -> None:
    """``ByronBlockNotSupported`` is a ``NotImplementedError`` (plan §4.4: no new rejection).

    ChainDB's inline Byron header fallback and the Mithril and replay readers
    catch ``NotImplementedError``; the typed error must still reach them.
    """
    assert issubclass(ByronBlockNotSupported, NotImplementedError)
    assert not issubclass(ByronBlockNotSupported, ValueError)


@pytest.mark.parametrize("path", _goldens(N2N, "Header"), ids=_ids)
def test_chain_sync_header_decode_by_ns_index(path: Path) -> None:
    """Chain-sync decodes ``[index, tag24 header]`` with ``era_of_index(index)``.

    Shelley..Conway decode to their own era; Byron raises the typed
    ``ByronBlockNotSupported`` (never a misread, Byron is m7.2.13); Dijkstra is
    ``UnsupportedEra`` before any decoder runs.
    """
    from vibe.cardano.serialization.block import decode_block_header_raw

    name, _ = _era_label(path)
    index_term, payload = _items(_term(path.read_bytes()))
    index = _int(index_term)
    if index == DIJKSTRA_ERA_INDEX:
        with pytest.raises(UnsupportedEra):
            era_of_index(index)
        return
    era = era_of_index(index)
    if era is CardanoEra.BYRON:
        with pytest.raises(ByronBlockNotSupported):
            decode_block_header_raw(path.read_bytes(), era)
        return
    assert decode_block_header_raw(_unwrap24(payload), era).era is era
    assert era.name == name.upper()


@pytest.mark.parametrize("path", _goldens(DISK, "Block"), ids=_ids)
def test_chain_sync_header_wrapper_uses_the_n2n_index(path: Path) -> None:
    """The ChainDB wraps a stored block's header with the index of the N2N ``Header_*`` golden."""
    from vibe.cardano.storage.chaindb import ChainDB

    name, _ = _era_label(path)
    wrapped = ChainDB._extract_header_from_block(path.read_bytes())
    assert wrapped is not None
    n2n_index = _int(_items(_term((N2N / f"Header_{path.name.split('_', 1)[1]}").read_bytes()))[0])
    assert wrapped[0] == n2n_index
    _expect_era(wrapped[0], name)


@pytest.mark.parametrize("name", ["Block_Byron_EBB", "Block_Byron_regular"])
def test_mithril_tip_reader_tells_ebb_from_main_block(name: str) -> None:
    """Tag 0 is an EBB (``[magic, prev, proof, [epoch, difficulty], extra]``), tag 1 a main block."""
    from vibe.cardano.sync.mithril import _extract_slot_and_hash

    path = DISK / name
    if not path.is_file():
        pytest.skip("goldens not checked out")
    slot, block_hash = _extract_slot_and_hash(path.read_bytes())
    assert len(block_hash) == 32
    # Haskell forges the goldens' EBB with ``forgeEBB cfg (SlotNo 0)`` and the
    # regular block at ``SlotNo 1`` (``exampleEBB``/``exampleBlock``,
    # vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/unstable-byron-testlib/
    # Test/Consensus/Byron/Examples.hs:132-150). An EBB has no slot of its own:
    # its slot is the first slot of its epoch (``boundaryBlockSlot``), epoch 0 here.
    assert slot == (0 if name.endswith("EBB") else 1)
