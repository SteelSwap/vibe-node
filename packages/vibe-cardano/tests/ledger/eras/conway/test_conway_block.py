"""Conway transactions inside a block: the strict block codec's tx part decoders (m7.1.12b).

With Conway's ``TX_PARTS`` registered (``eras/conway/block_body.py``, installed by
``register_block_decoders``), the strict block codec decodes every transaction part
of a Conway block body with the era's own decoders at ``eraProtVerLow`` = 9, as
``DecCBOR (Annotator (AlonzoBlockBody era))`` does
(cardano-ledger eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:212-255):
a part Haskell refuses makes the block undecodable (LTX-16, SER-15).

Evidence, strongest first (``../golden/conway_block.oracle.jsonl``, the pinned 11.2.4
ledger oracle, ``python -m vibe.tools.oracle.conway_block_vectors``):

* **Haskell-adopted chain**: every Conway block of the preview ImmutableDB chunks
  30380-30382 (460 blocks, 418 transactions). The oracle's ``disk-block`` decode of
  each gives its header hash, and its ``tx`` decode of each transaction (reassembled
  from the parts) its TxId; vibe's typed decode must give both, the body hash and
  size of the header, ``verifyBlockIntegrity``, and, through
  ``AlonzoBlockBody.from_txs`` over the typed transactions, the exact body bytes
  (434 blocks) or the same parts under Haskell's definite heads (the 26 blocks whose
  producer wrote indefinite segments; m7.1.12a's count).
* **Haskell golden**: ``disk``, ``n2n`` and ``n2c`` ``Block_Conway`` (one
  transaction), with the oracle's header hash and TxId.
* **Oracle verdicts on tx-part mutations** inside three real Conway blocks: a 63- or
  65-byte signature, a trailing item in a ``WitVKey``, duplicate and unknown keys,
  body key 6, empty certificates (with and without tag 258), a non-minimal or
  missing fee, an indefinite body, empty vkey witnesses, a repeated vkey witness,
  and auxiliary-data forms. vibe's block verdict must be Haskell's.
* **Oracle verdicts on the part checks' mutation classes** (M7.1.10c, group
  ``part-mutation``, 148 rows: 56 accepted, 92 refused), each inside a real Conway
  transaction of the same blocks: a native script with a ``RequireMOf`` count past
  ``Int`` or a negative or bignum slot at witness key 1, in the auxiliary data and in
  a reference script; ``WitVKey`` and ``BootstrapWitness`` fields as indefinite-length
  bytes; auxiliary data under tags 258, 260 and 55799; tag 55799 around the witness
  set. vibe's block verdict must be Haskell's, and the checks switched off are caught.
  The 24 rows with 2000- or 15,000-deep scripts are strict xfails on the fork
  (VNODE-686; ``tests/conformance/divergences/serialization.toml``).
* m7.1.12a's structural rows on the Conway bases (index ranges, counts, list heads),
  decoded again with the typed parts: the same outcome as with raw slices, which
  m7.1.12a checks against Haskell.

Failure offsets and texts inside a part are the pycardano fork's (held off, text
only, as for whole transactions; docs/development/milestones.md, S1/S3/S5).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.consensus.shelley.block import (
    block_matches_header,
    get_header,
    mk_shelley_block,
)
from vibe.cardano.consensus.shelley.integrity import verify_block_integrity
from vibe.cardano.core_types import TxAuxData, TxWits, original_cbor
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.alonzo.block_body import (
    AlonzoBlockBody,
    AlonzoSegWitTx,
    mk_alonzo_block_body,
)
from vibe.cardano.ledger.eras.conway import tx as conway_tx
from vibe.cardano.ledger.eras.conway.block_body import TX_PARTS, conway_block_txs
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBody
from vibe.cardano.ledger.eras.shelley.block_body import RAW_TX_PARTS
from vibe.cardano.serialization import cardano_block as cb

pytestmark = pytest.mark.golden

TESTS = Path(__file__).resolve().parents[3]
REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLDEN / "disk"
N2N = GOLDEN / "CardanoNodeToNodeVersion2"
N2C = GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"
VECTORS = TESTS / "ledger/eras/golden/conway_block.oracle.jsonl"
META = VECTORS.with_name("conway_block.oracle.meta.json")
CONWAY = lb.era_version("Conway")

#: Preview's ``slotsPerKESPeriod`` (shelley-genesis.json).
PREVIEW_SLOTS_PER_KES_PERIOD = 129600
#: ``slotsPerKESPeriod`` of the ledger's test globals (Core/Utils.hs:42).
TEST_SLOTS_PER_KES_PERIOD = 20
#: ``bsize = 2345`` of the example header (TPraos/Examples.hs:138).
EXAMPLE_BSIZE = 2345

needs_goldens = pytest.mark.skipif(
    not DISK.is_dir(), reason="vendor/ouroboros-consensus is not checked out"
)

ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines()]
CHAIN = [r for r in ROWS if r["group"] == "chain"]
MUTATIONS = [r for r in ROWS if r["group"] == "mutation"]
PART_CHECKS = [r for r in ROWS if r["group"] == "part-mutation"]
#: The 2000- and 15,000-deep native scripts: the pinned fork refuses them before any
#: vibe code runs; strict xfails owned by the VNODE-686 repin (serialization.toml).
DEEP = ("native_nested_2000_", "native_nested_15000_")


@pytest.fixture(autouse=True)
def strict_codecs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fresh registry: the strict block decoders and Conway's landed part decoders."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.protocol.praos.header import decode_header

    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    monkeypatch.setattr(lb, "_TX_PARTS", dict(lb._DEFAULT_TX_PARTS))
    cb.register_header_decoder(CardanoEra.CONWAY, lambda d, _ctxt: decode_header(d))
    lb.register_block_decoders()


def _strict(data: bytes, dec=cb.decode_disk_block_strict) -> tuple[cb.CardanoBlock, lb.Block]:  # type: ignore[no-untyped-def]
    return decode_full(Version(0), "CardanoBlock", dec, data)  # type: ignore[return-value]


@pytest.fixture(scope="module")
def corpus() -> dict[str, dict]:
    from vibe.tools.oracle.conway_block_vectors import cases

    if not DISK.is_dir():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    return {r["id"]: r for r in cases()}


# ---------------------------------------------------------------------------
# The frozen rows
# ---------------------------------------------------------------------------


def test_vectors_are_from_a_pinned_image() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    meta = json.loads(META.read_text())
    assert is_pinned(meta["image_id"])
    assert meta["rows"] == len(ROWS)
    assert (len(CHAIN), sum(len(r["txids"]) for r in CHAIN)) == (460, 418)


def test_vectors_cover_the_corpus(corpus: dict[str, dict]) -> None:
    assert [r["id"] for r in ROWS] == list(corpus)
    for r in ROWS:
        assert (
            hashlib.sha256(bytes.fromhex(corpus[r["id"]]["cbor"])).hexdigest()
            == (r["cbor_sha256"])
        )


def test_the_mutation_corpus_has_both_verdicts() -> None:
    ok = sum(r["ok"] for r in MUTATIONS)
    assert (ok, len(MUTATIONS) - ok) == (23, 60), (ok, len(MUTATIONS))


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen answer (skips without the image)."""
    from vibe.tools.oracle import conway_block_vectors as gen
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    with SubprocessLedgerOracle() as oracle:
        answers = [gen._ask(oracle, r) for r in gen.cases()]
    assert gen._dumps(answers) == VECTORS.read_text()


# ---------------------------------------------------------------------------
# The goldens
# ---------------------------------------------------------------------------


@needs_goldens
@pytest.mark.parametrize(
    ("path", "dec"),
    [
        (DISK / "Block_Conway", cb.decode_disk_block_strict),
        (N2N / "Block_Conway", cb.decode_n2n_block_strict),
        (N2C / "Block_Conway", cb.decode_n2c_block_strict),
    ],
    ids=["disk", "n2n", "n2c"],
)
def test_golden_decodes_with_typed_parts(path: Path, dec) -> None:  # type: ignore[no-untyped-def]
    """Typed parts; the oracle's header hash and TxId; the header's body hash; Haskell's integrity."""
    row = ROWS[0]
    assert row["id"] == "golden/disk/Block_Conway" and row["ok"]
    env, blk = _strict(path.read_bytes(), dec)
    body = blk.block_body
    assert isinstance(body, AlonzoBlockBody)
    (tx,) = conway_block_txs(body)
    assert isinstance(tx.body, ConwayTxBody) and isinstance(tx.wits, TxWits)
    assert tx.aux_data is None or isinstance(tx.aux_data, TxAuxData)
    assert [t.tx_id().hex() for t in conway_block_txs(body)] == row["txids"]
    shelley = mk_shelley_block(blk)
    assert shelley.shelley_block_header_hash.hex() == row["header_hash"]
    hb = blk.block_header.body
    assert lb.hash_block_body(body) == hb.body_hash
    # The example header's size is a literal, not the body's (test_block_body.py).
    assert hb.body_size == EXAMPLE_BSIZE
    assert block_matches_header(get_header(shelley), shelley)
    # The Praos example's signature is over the TPraos body: Haskell's verdict is
    # False (m7.3.8c, test_block_integrity.py).
    assert verify_block_integrity(TEST_SLOTS_PER_KES_PERIOD, shelley) is False
    assert serialize_encoding(CONWAY, lambda e: lb.encode_block(e, blk)) == env.raw
    assert AlonzoBlockBody.from_txs(conway_block_txs(body), CONWAY) == body


# ---------------------------------------------------------------------------
# The Haskell-adopted chain
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def chain_blocks(corpus: dict[str, dict]) -> list[tuple[dict, bytes]]:
    return [(r, bytes.fromhex(corpus[r["id"]]["cbor"])) for r in CHAIN]


def test_every_tx_id_is_haskells(chain_blocks: list[tuple[dict, bytes]]) -> None:
    """The TxId gate: every Conway transaction of the chunks, decoded inside its block."""
    seen = 0
    for row, data in chain_blocks:
        assert row["ok"]
        _env, blk = _strict(data)
        txs = conway_block_txs(blk.block_body)  # type: ignore[arg-type]
        assert [t.tx_id().hex() for t in txs] == row["txids"], row["id"]
        assert mk_shelley_block(blk).shelley_block_header_hash.hex() == row["header_hash"]
        seen += len(txs)
    assert seen == 418


def test_typed_blocks_match_their_headers_and_verify(
    chain_blocks: list[tuple[dict, bytes]],
) -> None:
    for row, data in chain_blocks:
        env, blk = _strict(data)
        hb = blk.block_header.body
        assert lb.hash_block_body(blk.block_body) == hb.body_hash, row["id"]
        assert lb.block_body_size(blk.block_body) == hb.body_size, row["id"]
        assert verify_block_integrity(PREVIEW_SLOTS_PER_KES_PERIOD, mk_shelley_block(blk))
        assert serialize_encoding(CONWAY, lambda e, b=blk: lb.encode_block(e, b)) == env.raw


def test_from_txs_reproduces_every_adopted_body(chain_blocks: list[tuple[dict, bytes]]) -> None:
    """``from_txs`` over the typed transactions: the exact bytes and hash, or Haskell's own heads.

    For the 26 blocks whose producer wrote indefinite segments, Haskell's constructor
    (``encodeFoldableEncoder``: definite up to 23 items) gives other heads over the
    same parts; their adopted hash is over the original bytes (test above).
    """
    exact = indefinite = 0
    for _row, data in chain_blocks:
        body = _strict(data)[1].block_body
        assert isinstance(body, AlonzoBlockBody)
        txs = conway_block_txs(body)
        rebuilt = AlonzoBlockBody.from_txs(txs, CONWAY)
        assert rebuilt.abb_tx_values == body.abb_tx_values or not txs
        if rebuilt == body:
            assert rebuilt.hash == body.hash and rebuilt.size == body.size
            exact += 1
            continue
        assert [s[:1] for s in body.segments()] == [b"\x9f", b"\x9f", b"\xbf", b"\x9f"]
        assert rebuilt.txs() == body.txs()
        assert rebuilt == mk_alonzo_block_body(body.txs(), CONWAY)
        indefinite += 1
    assert (exact, indefinite) == (434, 26)


# ---------------------------------------------------------------------------
# Haskell's verdicts on tx-part mutations
# ---------------------------------------------------------------------------


def _verdict(data: bytes) -> tuple[bool, object]:
    try:
        return True, _strict(data)[1]
    except DecoderError as e:
        return False, e


@pytest.mark.parametrize("row", MUTATIONS, ids=[r["id"] for r in MUTATIONS])
def test_block_verdict_is_haskells(row: dict, corpus: dict[str, dict]) -> None:
    ok, got = _verdict(bytes.fromhex(corpus[row["id"]]["cbor"]))
    assert ok == row["ok"], f"vibe {got!r}, Haskell {row['error']}"
    if ok:
        assert isinstance(got, lb.Block)
        assert mk_shelley_block(got).shelley_block_header_hash.hex() == row["header_hash"]
        for t in conway_block_txs(got.block_body):  # type: ignore[arg-type]
            raw = t.body.original_bytes()
            assert bytes(t.tx_id()) == hashlib.blake2b(raw, digest_size=32).digest()


# --- M7.1.10c: the part checks' mutation classes, block-level Haskell verdicts ----------


def _part_verdict(data: bytes) -> tuple[bool, object]:
    try:
        return True, _strict(data)[1]
    except DecoderError as e:
        return False, e
    except RecursionError as e:  # the fork's NativeScript on a deep script (held off)
        return False, e


def test_the_part_check_corpus_covers_the_classes() -> None:
    """37 classes on each of the 4 base transactions; both verdicts (M7.1.10c)."""
    from vibe.tools.oracle.conway_block_vectors import part_check_mutations

    names = [n for n, *_ in part_check_mutations()]
    assert len(names) == len(set(names)) == 37
    assert [r["id"].rsplit("/", 1)[1] for r in PART_CHECKS] == names * 4
    ok = sum(r["ok"] for r in PART_CHECKS)
    assert (ok, len(PART_CHECKS) - ok) == (56, 92), (ok, len(PART_CHECKS))
    verdict = {r["id"].rsplit("/", 1)[1]: r["ok"] for r in PART_CHECKS}
    for place in ("wits", "aux", "out_ref"):
        for name in ("mof_int_max", "start_word64_max", "nested_2000", "nested_15000"):
            assert verdict[f"native_{name}_{place}"], (name, place)
        for name in ("mof_int_max_plus_1", "mof_bignum", "start_negative", "expire_bignum"):
            assert not verdict[f"native_{name}_{place}"], (name, place)
    assert verdict["boot_ok"] and verdict["aux_tag_259"]
    assert not any(verdict[n] for n in names if n.endswith(("_chunked", "55799", "258", "260")))


@pytest.mark.parametrize("row", PART_CHECKS, ids=[r["id"] for r in PART_CHECKS])
def test_part_check_verdict_is_haskells(row: dict, corpus: dict[str, dict]) -> None:
    """The strict Conway block codec (``decode_disk_block_strict``) gives Haskell's block
    verdict for each M7.1.10b mutation class inside a real block: a native script out of
    ``Int`` / ``Word64`` at witness key 1, in the auxiliary data and in a reference
    script; a ``WitVKey`` or ``BootstrapWitness`` field as indefinite-length bytes; the
    auxiliary data under a tag other than 259; tag 55799 around the witness set.
    """
    ok, got = _part_verdict(bytes.fromhex(corpus[row["id"]]["cbor"]))
    if ok != row["ok"]:
        raise AssertionError(
            f"vibe refuses, Haskell accepts: {got!r}"
            if row["ok"]
            else f"vibe accepts, Haskell refuses: {row['error']}"
        )
    if ok:
        assert isinstance(got, lb.Block)
        assert mk_shelley_block(got).shelley_block_header_hash.hex() == row["header_hash"]


def _part_check_failures() -> set[str]:
    """The classes (deep scripts aside) whose block verdict differs from Haskell's."""
    from vibe.tools.oracle.conway_block_vectors import cases

    by_id = {r["id"]: r for r in cases()}
    bad = set()
    for r in PART_CHECKS:
        if r["id"].rsplit("/", 1)[1].startswith(DEEP):
            continue
        if _part_verdict(bytes.fromhex(by_id[r["id"]]["cbor"]))[0] != r["ok"]:
            bad.add(r["id"].rsplit("/", 1)[1])
    return bad


#: The out-of-range native-script classes at witness key 1 and in the auxiliary data:
#: refused by the fork's ``NativeScript`` itself since pycardano PR #22 (the repin onto
#: fork main 796d8a8).
NATIVE_OUT_OF_RANGE = frozenset(
    f"native_{name}_{place}"
    for name in ("mof_int_max_plus_1", "mof_bignum", "start_negative", "expire_bignum")
    for place in ("wits", "aux")
)

#: The same classes in a reference script (the body's outputs).
NATIVE_OUT_OF_RANGE_REF = frozenset(
    f"native_{name}_out_ref"
    for name in ("mof_int_max_plus_1", "mof_bignum", "start_negative", "expire_bignum")
)

#: Classes the repinned fork refuses on its own: since pycardano PR #19 (M7.1.4e: bytes
#: are definite below version 12, tag 55799 is refused) and, since PR #22, the
#: out-of-range native scripts. Haskell refuses them, and with vibe's second decode off
#: the block verdict is still Haskell's, so vibe's checks are a second layer there (the
#: VNODE-686 cleanup row, milestones.md S1/S3/S5).
FORK_REFUSES = (
    frozenset(
        {
            "vkey_key_chunked",
            "vkey_sig_chunked",
            "boot_key_chunked",
            "boot_sig_chunked",
            "boot_cc_chunked",
            "boot_attrs_chunked",
            "aux_tag_55799_map",
            "aux_tag_55799_tag_259",
            "wits_tag_55799",  # cbor2 drops the self-describe tag; the fork now refuses it
        }
    )
    | NATIVE_OUT_OF_RANGE
    | NATIVE_OUT_OF_RANGE_REF
)


@needs_goldens
def test_part_checks_switched_off_change_no_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutant: the witness-set and auxiliary-data part decoders without vibe's second
    decode (the fork's verdict alone). Before the repin onto fork main 796d8a8 they
    accepted the native scripts out of ``Int`` / ``Word64`` at witness key 1 and in the
    auxiliary data, which Haskell's block decoder refuses; since pycardano PR #22 the
    fork refuses them itself, so every class, :data:`FORK_REFUSES` included, keeps
    Haskell's verdict without the checks.
    """
    fork_part = conway_tx._fork_part

    def fork_only(d, label, decode, _check):  # type: ignore[no-untyped-def]
        return fork_part(d, label, decode, lambda c: c.skip_well_formed())

    verdict = {r["id"].rsplit("/", 1)[1]: r["ok"] for r in PART_CHECKS}
    assert not any(verdict[n] for n in FORK_REFUSES)
    monkeypatch.setattr(conway_tx, "_fork_part", fork_only)
    assert _part_check_failures() == set()


@needs_goldens
def test_body_reference_script_check_switched_off_changes_no_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutant: the body part decoder without ``tx_out.check_native_script_ref``. The
    out-of-range reference scripts it caught before the repin onto fork main 796d8a8
    are refused by the fork's ``NativeScript`` itself (pycardano PR #22).
    """
    from vibe.cardano.ledger.eras.conway import tx_out

    verdict = {r["id"].rsplit("/", 1)[1]: r["ok"] for r in PART_CHECKS}
    assert not any(verdict[n] for n in NATIVE_OUT_OF_RANGE_REF)
    monkeypatch.setattr(tx_out, "check_native_script_ref", lambda d: d.skip_well_formed())
    assert _part_check_failures() == set()


def test_m7_1_12a_rows_give_the_same_outcome_with_typed_parts() -> None:
    """m7.1.12a's structural Conway rows: typed parts change no outcome (raw is Haskell's there)."""
    from vibe.tools.oracle.block_body_vectors import cases

    if not DISK.is_dir():
        pytest.skip("vendor/ouroboros-consensus is not checked out")
    rows = [r for r in cases() if r["era"] == "Conway"]
    assert len(rows) == 52

    def outcome(data: bytes, parts) -> object:  # type: ignore[no-untyped-def]
        try:
            blk = decode_full(CONWAY, "Block", lambda d: lb.decode_block(d, "Conway", parts), data)
        except DecoderError as e:
            return (type(e).__name__, str(e))
        return blk.block_body

    for r in rows:
        data = bytes.fromhex(r["cbor"])
        assert outcome(data, TX_PARTS) == outcome(data, RAW_TX_PARTS), r["id"]


# ---------------------------------------------------------------------------
# The parts, the constructor and the registry
# ---------------------------------------------------------------------------


def test_the_parts_are_the_whole_transactions(corpus: dict[str, dict]) -> None:
    """A block's typed transaction is the one ``decode_conway_tx`` gives for its record."""
    from vibe.tools.oracle.conway_block_vectors import block_txs

    data = bytes.fromhex(corpus["multi/30380/3/control"]["cbor"])
    txs = conway_block_txs(_strict(data)[1].block_body)  # type: ignore[arg-type]
    whole = [decode_full(CONWAY, "Tx", decode_conway_tx, raw) for raw in block_txs(data)]
    assert len(txs) == len(whole) >= 2
    for a, b in zip(txs, whole, strict=True):
        assert isinstance(a, ConwayTx)
        assert a.to_cbor() == b.to_cbor()
        assert (a.tx_id(), a.size(), a.aux_data_hash()) == (b.tx_id(), b.size(), b.aux_data_hash())
        assert a.body.raw == b.body.raw
        assert a.seg_wit_tx() == b.seg_wit_tx()
        assert bytes(a.tx.id) == bytes(a.tx_id())


def test_raw_bodies_have_no_typed_transactions(corpus: dict[str, dict]) -> None:
    data = bytes.fromhex(corpus["multi/30380/3/control"]["cbor"])
    raw = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, data).raw
    body = decode_full(CONWAY, "Block", lambda d: lb.decode_block(d, "Conway"), raw).block_body
    assert body == _strict(data)[1].block_body  # the typed values are not compared
    with pytest.raises(ValueError, match="without the era's tx part decoders"):
        conway_block_txs(body)  # type: ignore[arg-type]
    assert AlonzoBlockBody.from_txs([], CONWAY).typed_txs(conway_tx.conway_seg_wit_tx) == ()


def test_register_block_decoders_installs_conways_parts() -> None:
    assert lb._TX_PARTS["Conway"] is TX_PARTS
    lb.register_block_decoders()  # idempotent
    assert lb._TX_PARTS["Conway"] is TX_PARTS
    with pytest.raises(ValueError, match="already registered"):
        lb.register_tx_part_decoders("Conway", TX_PARTS)
    for era in ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage"):
        # m7.1.15a registers these at import, not through _TX_PARTS_MODULE, so after
        # this file's fresh registry ``register_block_decoders`` leaves them alone.
        assert era not in lb._TX_PARTS_MODULE
        assert lb._TX_PARTS[era] is lb._DEFAULT_TX_PARTS[era]


def test_dijkstra_versions_are_upgrade_track() -> None:
    from vibe.cardano.binary.decoder import VersionedDecoder

    for dec in (conway_tx.decode_conway_tx_wits, conway_tx.decode_conway_tx_aux_data):
        with pytest.raises(NotImplementedError, match="upgrade-track"):
            dec(VersionedDecoder(b"\xa0", Version(12)))


# ---------------------------------------------------------------------------
# Mutation checks: each port detail is load-bearing
# ---------------------------------------------------------------------------


def _mutation_failures() -> set[str]:
    from vibe.tools.oracle.conway_block_vectors import cases

    by_id = {r["id"]: r for r in cases()}
    bad = set()
    for r in MUTATIONS:
        ok, _ = _verdict(bytes.fromhex(by_id[r["id"]]["cbor"]))
        if ok != r["ok"]:
            bad.add(r["id"].rsplit("/", 1)[1])
    return bad


@needs_goldens
def test_raw_slices_would_accept_what_haskell_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without Conway's part decoders every refused part mutation would be accepted."""
    monkeypatch.setitem(lb._TX_PARTS, "Conway", RAW_TX_PARTS)
    caught = _mutation_failures()
    assert {
        "wits_sig_63",
        "wits_vkey_trailing_item",
        "body_dup_key",
        "body_key_6",
        "body_empty_certs",
        "aux_metadata_text_65",
    } <= caught
    assert "body_non_minimal_fee" not in caught


@needs_goldens
def test_a_witness_decoder_that_skips_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    lenient = lb.TxPartDecoders(TX_PARTS.body, lambda d: d.skip_term(), TX_PARTS.aux_data)
    monkeypatch.setitem(lb._TX_PARTS, "Conway", lenient)
    caught = _mutation_failures()
    assert {"wits_sig_63", "wits_sig_65", "wits_dup_key", "wits_empty_vkeys"} <= caught
    assert not any(c.startswith(("body_", "aux_")) for c in caught)


def test_from_txs_without_the_aux_data_is_caught(
    chain_blocks: list[tuple[dict, bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The constructor must read every part: dropping ``auxDataTxL`` changes the adopted hashes."""

    def no_aux(self: ConwayTx) -> AlonzoSegWitTx:
        wits = original_cbor(self.wits)
        assert wits is not None
        return AlonzoSegWitTx(self.body.original_bytes(), wits, self.is_valid, None)

    monkeypatch.setattr(ConwayTx, "seg_wit_tx", no_aux)
    differ = 0
    for _row, data in chain_blocks:
        body = _strict(data)[1].block_body
        txs = conway_block_txs(body)  # type: ignore[arg-type]
        if txs and AlonzoBlockBody.from_txs(txs, CONWAY).hash != body.hash:  # type: ignore[union-attr]
            differ += 1
    assert differ > 0


def test_the_flags_come_from_the_is_valid_segment(corpus: dict[str, dict]) -> None:
    """A Phase2Invalid index makes that transaction's typed flag false, and back again."""
    data = bytes.fromhex(corpus["multi/30380/3/control"]["cbor"])
    body = _strict(data)[1].block_body
    assert isinstance(body, AlonzoBlockBody)
    txs = conway_block_txs(body)
    flipped = [
        conway_tx.conway_seg_wit_tx(t.body, t.wits, i != 1, t.aux_data) for i, t in enumerate(txs)
    ]
    rebuilt = AlonzoBlockBody.from_txs(flipped, CONWAY)
    assert rebuilt.abb_is_valid_indices == (1,)
    assert [t.is_valid for t in conway_block_txs(rebuilt)] == [i != 1 for i in range(len(txs))]
    assert rebuilt.abb_txs_body_bytes == body.abb_txs_body_bytes
    assert rebuilt.hash != body.hash
    assert original_cbor(txs[0].wits) is not None


# --- the block's part decoders give the whole transaction's verdict (wave K) --------------

#: The 11.2.4 oracle's Conway tx verdicts (M7.1.11, M7.1.10b's ``witness`` group).
TX_VECTORS = TESTS / "ledger/golden/conway_tx.oracle.jsonl"


def _split_tx(raw: bytes, version: Version) -> tuple[bytes, bytes, bytes | None] | None:
    """``[body, wits, flag?, aux / null]`` as its parts' bytes; None for a malformed record."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import TokenType

    d = VersionedDecoder(raw, version)
    try:
        n = d.decode_list_len()
        if n not in (3, 4):
            return None
        parts = []
        for i in range(n):
            start = d.offset()
            if n == 4 and i == 2:
                if d.peek_token_type() is not TokenType.BOOL:
                    return None
                d.decode_bool()
                continue
            null = d.peek_token_type() is TokenType.NULL
            d.skip_well_formed()  # type: ignore[attr-defined]
            parts.append(None if null else raw[start : d.offset()])
        if d.offset() != len(raw) or parts[0] is None or parts[1] is None:
            return None
    except DecoderError:
        return None
    return parts[0], parts[1], parts[2]


def _ok(version: Version, label: str, dec, raw: bytes) -> bool:  # type: ignore[no-untyped-def]
    try:
        decode_full(version, label, dec, raw)
    except DecoderError:
        return False
    return True


def _parts_vs_whole() -> list[tuple[str, bool, bool]]:
    """(row id, whole-tx verdict, block parts' verdict) for every well-formed record."""
    from vibe.tools.oracle import conway_tx_vectors as vectors

    bases = [raw for _, raw in vectors.mutation_bases()]
    out = []
    for line in TX_VECTORS.read_text().splitlines():
        row = json.loads(line)
        if row["group"] == "mutation":
            raw = vectors.apply_patch(bases[row["base"]], row["patch"])
        elif "cbor" in row:
            raw = bytes.fromhex(row["cbor"])
        else:
            continue  # the preview txs: the block corpus above decodes them in place
        version = Version(row.get("version", int(CONWAY)))
        if int(version) != int(CONWAY):
            continue
        split = _split_tx(raw, version)
        if split is None:
            continue
        try:
            whole = _ok(version, "Tx", decode_conway_tx, raw)
        except NotImplementedError:
            continue
        body, wits, aux = split
        parts = (
            _ok(version, "TxBody", TX_PARTS.body, body)
            and _ok(version, "TxWits", TX_PARTS.wits, wits)
            and (aux is None or _ok(version, "TxAuxData", TX_PARTS.aux_data, aux))
        )
        out.append((f"{row['group']}/{row['case']}", whole, parts))
    return out


def test_block_parts_give_the_whole_transactions_verdict() -> None:
    """Haskell's block body decodes each part with the transaction's own ``DecCBOR
    (Annotator ...)`` (I:212-255), so a part the transaction refuses makes the block
    undecodable. On every well-formed record of ``conway_tx.oracle.jsonl`` the three
    part decoders together give ``decode_conway_tx``'s verdict, which those rows hold
    to Haskell's (``test_conway_tx.py``, ``test_tx_wits.py``): M7.1.10b's ``WitVKey``,
    bootstrap, native-script and aux-head checks included.
    """
    rows = _parts_vs_whole()
    differ = [(i, w, p) for i, w, p in rows if w != p]
    assert not differ, differ[:10]
    # 942 well-formed records at the 11.2.4 pin, all 119 witness rows among them: 69
    # refused (79 before the repin onto fork main 796d8a8; the 10 deep native-script
    # rows are accepted now, as Haskell accepts them).
    assert len(rows) >= 900
    assert sum(1 for i, w, _ in rows if i.startswith("witness/")) == 119
    assert sum(1 for i, w, _ in rows if i.startswith("witness/") and not w) >= 65


def test_block_parts_without_vibes_checks_give_the_same_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutant: the part decoders without M7.1.10b's checks. Before the repin onto fork
    main 796d8a8 they accepted witness rows the whole transaction (and Haskell) refuses;
    since pycardano PRs #19 and #22 the fork refuses them itself, so the parts still give
    the whole transaction's verdict (the checks are the VNODE-686 cleanup row's second
    layer).
    """
    fork_part = conway_tx._fork_part

    def fork_only(d, label, decode, _check):  # type: ignore[no-untyped-def]
        return fork_part(d, label, decode, lambda c: c.skip_well_formed())

    monkeypatch.setattr(conway_tx, "_fork_part", fork_only)
    differ = [i for i, w, p in _parts_vs_whole() if w != p]
    assert not differ, differ[:10]
