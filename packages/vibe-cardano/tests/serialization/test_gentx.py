"""The Cardano ``GenTx``/``GenTxId`` codecs decode as the 11.2.4 node decodes them (m7.1.13a).

The codecs under test are ``vibe.cardano.serialization.gentx``: the hard-fork
``NS`` of ``tag24(tx)``, the transaction decoded by the era's registered codec at
its ``eraProtVerLow`` with all bytes consumed (Conway: m7.1.11's
``decode_conway_tx``), Haskell's re-encoding on the way out, and the ``matchTx``
support API.

Evidence, all Haskell's:

* ``golden/gentx.oracle.jsonl``: the pinned 11.2.4 ledger oracle's verdict, kinds
  ``gentx`` (``decodeNodeToNode``, ``CardanoNodeToNodeVersion2``) and ``n2c-gentx``
  (``decodeNodeToClient``, ``CardanoNodeToClientVersion19``), on the envelope probes,
  the short-signature class, the 12 frames a live node answered and a seeded
  Hypothesis corpus of 1100 mutations of Haskell-written Conway transactions in
  their ``GenTx``. Regenerate with ``python -m vibe.tools.oracle.gentx_vectors``.
  vibe must accept exactly what Haskell accepts, with Haskell's era index and
  TxId, write back Haskell's re-encoding, and fail at Haskell's byte offset;
* the ``GenTx_Conway``/``GenTxId_Conway`` consensus goldens (N2N V2 and N2C V19)
  and the ``GenTx_Byron`` golden (for ``matchTx`` across Byron);
* ``tests/conformance/vectors/ledger/n2c_submit.jsonl``: a live 11.2.4 node closed
  the connection on every 63-byte-signature ``GenTx`` and passed the controls to
  its mempool.

Every Shelley-based era now has a registered codec: Shelley to Babbage (1-5) are
m7.1.15a's (``test_pre_conway_tx.py`` checks those eras in depth) and Dijkstra (index 7)
is m7.1.13b's decode-only codec (its own evidence is ``test_dijkstra_gentx.py``); here
Dijkstra's rows must give Haskell's era and TxId and write back Dijkstra's three-item
re-encoding. Byron (M7.4.27) must raise ``ByronBlockNotSupported`` naming its owner; its
Haskell verdicts are frozen for that owner.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import DecoderError, DecoderErrorLeftover
from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported
from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.eras.conway.tx import (
    ConwayTx,
    decode_conway_gen_tx_id_payload,
    decode_conway_gen_tx_payload,
)
from vibe.cardano.serialization import gentx as g
from vibe.cardano.serialization.cardano_block import encode_serialised
from vibe.cardano.serialization.ns import encode_ns
from vibe.tools.oracle import gentx_vectors as vectors

pytestmark = [pytest.mark.serialization, pytest.mark.golden, pytest.mark.conformance]

TESTS = Path(__file__).resolve().parents[1]
REPO = TESTS.parents[2]
GOLDEN_DIR = TESTS / "serialization/golden"
ROWS = [json.loads(x) for x in (GOLDEN_DIR / "gentx.oracle.jsonl").read_text().splitlines() if x]
META = json.loads((GOLDEN_DIR / "gentx.oracle.meta.json").read_text())
PROBES = [r for r in ROWS if r["group"] == "probe"]
MUTATION_ROWS = [r for r in ROWS if r["group"] == "mutation"]
CONSENSUS = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
N2N = CONSENSUS / "CardanoNodeToNodeVersion2"
N2C = CONSENSUS / "QueryVersion3/CardanoNodeToClientVersion19"
#: ``vibe-node/ledger-oracle:11.2.4-e4`` (infra/ledger-oracle/README.md, "Pinned image").
PINNED_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"
UNREGISTERED: dict[int, str] = {}


def _require(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: run `git submodule update --init`")
    return path


def _decode(raw: bytes) -> g.GenTx:
    return decode_full(0, "GenTx", g.decode_gentx, raw)


def _ns_index(raw: bytes) -> int | None:
    """The ``NS`` index of a GenTx whose list head and index are well formed, else None."""
    try:
        d = VersionedDecoder(raw, 0)
        if d.decode_list_len() != 2:
            return None
        return d.decode_word8()
    except DecoderError:
        return None


def _b2b(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=32).hexdigest()


def _check(raw: bytes, row: dict) -> str:
    """Check that vibe's outcome on ``raw`` is Haskell's ``row``; return the outcome class.

    Plain comparisons (no ``assert`` over a decoded transaction): pytest would render it.
    """
    want = row["haskell"]["n2n"]
    try:
        tx = _decode(raw)
    except NotImplementedError as e:
        index = _ns_index(raw)
        owner = "2.13" if index == 0 else UNREGISTERED.get(index or -1)
        if owner is None or owner not in str(e):
            raise AssertionError(f"NotImplementedError outside an unregistered era: {e}") from e
        return "unregistered"
    except DecoderError as e:
        if want["ok"]:
            raise AssertionError(f"vibe refuses, Haskell accepts: {e}") from e
        if "offset" in want:
            if getattr(e, "offset", None) != want["offset"]:
                raise AssertionError(
                    f"refused at {getattr(e, 'offset', None)}, Haskell at {want['offset']}: "
                    f"{e} / {want['error']}"
                ) from e
            return "refused"
        # cborg's ``deserialiseFromBytes`` left input after the value.
        if not isinstance(e, DecoderErrorLeftover) or "leftover" not in want["error"]:
            raise AssertionError(f"{e!r} for Haskell's {want['error']}") from e
        return "leftover"
    if not want["ok"]:
        raise AssertionError(f"vibe accepts, Haskell refuses: {want['error']}")
    got = {"era_index": tx.era_index, "txid": tx.tx_id.hex()}
    if got != {"era_index": want["era_index"], "txid": want["txid"]}:
        raise AssertionError(f"differs from Haskell: {got} / {want}")
    inner = tx.tx.to_cbor()  # type: ignore[attr-defined]
    if tx.era_index == 7:
        # Haskell's re-encoding is recorded for Conway rows only: Dijkstra writes
        # [body, wits, aux / null] (OmitC flag, Dijkstra/Tx.hs:500-514).
        if not inner.startswith(b"\x83") or g.encode_gentx(tx) != encode_ns(
            7, encode_serialised(inner)
        ):
            raise AssertionError("encode_gentx is not [7, tag24(Dijkstra's toCBOR tx)]")
        return "accepted"
    hs = row["haskell"]
    same = (
        inner.hex() == hs["reencode"]
        if "reencode" in hs
        else (len(inner), _b2b(inner)) == (hs["reencode_len"], hs["reencode_blake2b"])
    )
    if not same:
        raise AssertionError("the re-encoding is not the bytes Haskell writes back")
    if g.encode_gentx(tx) != encode_ns(6, encode_serialised(inner)):
        raise AssertionError("encode_gentx is not [6, tag24(toCBOR tx)]")
    return "accepted"


@cache
def _bases() -> list[bytes]:
    bases = vectors.mutation_bases()
    assert [[n, _b2b(raw)] for n, raw in bases] == META["mutation_bases"]
    return [raw for _, raw in bases]


def _row_bytes(row: dict) -> bytes:
    if row["group"] == "probe":
        return bytes.fromhex(row["cbor"])
    return vectors.mutated_bytes(row, _bases())


# --- 1. the frozen oracle rows ------------------------------------------------------------


def test_the_vectors_are_the_pinned_oracles() -> None:
    assert META["oracle"]["image_id"] == PINNED_IMAGE
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert len(ROWS) == META["rows"]
    assert len(MUTATION_ROWS) == META["mutations"] == vectors.MUTATIONS >= 1000
    assert [r["case"] for r in ROWS] == list(range(len(ROWS)))


def test_n2n_and_n2c_decode_alike() -> None:
    """``CardanoNodeToNodeVersion2`` and ``CardanoNodeToClientVersion19`` run the same
    ``GenTx`` decoder (SerialiseNodeToNode.hs:153-158, SerialiseNodeToClient.hs:363-367;
    every era enabled at both, Cardano/Node.hs:288-316).
    """
    assert all(r["haskell"]["n2n"] == r["haskell"]["n2c"] for r in ROWS)


def test_the_frozen_probes_are_the_generators() -> None:
    assert [(r["name"], r["cbor"]) for r in PROBES] == [
        (n, raw.hex()) for n, raw in vectors.probe_cases()
    ]
    assert len({r["name"] for r in PROBES}) == len(PROBES)


def test_the_corpus_covers_the_short_signature_class() -> None:
    """Both verdicts, and each class of the review's short-signature mutations."""
    accepted = sum(r["haskell"]["n2n"]["ok"] for r in MUTATION_ROWS)
    assert 50 < accepted < 600, accepted
    names = [r["name"].split(": ", 1)[1] for r in MUTATION_ROWS]
    for cls, at_least in {
        "short sig": 150,
        "long sig": 20,
        "short vkey": 20,
        "short bytes": 50,
        "truncate": 50,
        "trailing": 30,
        "tag ": 30,
        "no tag": 10,
        "indefinite bytes": 30,
        "index ": 15,
        "NS head": 5,
    }.items():
        n = sum(x.startswith(cls) for x in names)
        assert n >= at_least, (cls, n)
    assert {r["base"] for r in MUTATION_ROWS} == set(range(len(_bases())))


@pytest.mark.parametrize("row", PROBES, ids=lambda r: r["name"])
def test_probe_outcome_is_haskells(row: dict) -> None:
    _check(_row_bytes(row), row)


@pytest.mark.parametrize("row", MUTATION_ROWS, ids=lambda r: f"case{r['case']}")
def test_mutation_outcome_is_haskells(row: dict) -> None:
    _check(_row_bytes(row), row)


def test_every_outcome_class_is_exercised() -> None:
    """Accepted, refused at an offset, and leftover. With every Shelley-based era
    registered (m7.1.13a, m7.1.15a, m7.1.13b) no row is left unregistered: all 1179
    get Haskell's verdict (134 Conway and 4 Dijkstra-index rows accepted).
    """
    seen: dict[str, int] = {}
    for r in ROWS:
        cls = _check(_row_bytes(r), r)
        seen[cls] = seen.get(cls, 0) + 1
    assert seen == {"accepted": 138, "refused": 1020, "leftover": 21}, seen


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen answer (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or image_id(DEFAULT_IMAGE) != PINNED_IMAGE:
        pytest.skip(f"the e4 ledger oracle image is not {DEFAULT_IMAGE}")
    assert is_pinned(PINNED_IMAGE)
    with SubprocessLedgerOracle() as oracle:
        answers = [vectors.ask(oracle, _row_bytes(r), r["group"] == "mutation") for r in ROWS]
    assert answers == [r["haskell"] for r in ROWS]


# --- 2. the goldens -----------------------------------------------------------------------


@pytest.mark.parametrize("directory", [N2N, N2C], ids=["n2n", "n2c"])
def test_the_conway_goldens_round_trip(directory: Path) -> None:
    """``GenTx_Conway`` and ``GenTxId_Conway`` decode, re-encode byte for byte, and
    ``gentx_id`` of the one is the other (``exampleGenTxId = txId exampleGenTx``).
    """
    raw = _require(directory / "GenTx_Conway").read_bytes()
    raw_id = _require(directory / "GenTxId_Conway").read_bytes()
    tx = _decode(raw)
    txid = decode_full(0, "GenTxId", g.decode_gentxid, raw_id)
    assert tx.era_index == txid.era_index == 6 and isinstance(tx.tx, ConwayTx)
    # Haskell's re-encoding of the golden is the golden: the transaction is the
    # canonical 4-item form with a 1-byte list head.
    assert g.encode_gentx(tx) == raw
    assert g.encode_gentxid(txid) == raw_id
    assert g.gentx_id(tx) == txid
    assert (
        tx.tx_id
        == tx.tx.tx_id()
        == TxId(hashlib.blake2b(tx.tx.body.original_bytes(), digest_size=32).digest())
    )


def test_the_eleven_exports_agree() -> None:
    """m7.1.11's ``decode_conway_gen_tx_payload`` gives the same TxId as the registry."""
    raw = _require(N2N / "GenTx_Conway").read_bytes()
    tx_id, _ = decode_full(0, "GenTx", decode_conway_gen_tx_payload, raw[2:])
    assert tx_id == _decode(raw).tx_id
    raw_id = _require(N2N / "GenTxId_Conway").read_bytes()
    assert decode_full(0, "GenTxId", decode_conway_gen_tx_id_payload, raw_id[2:]) == tx_id


def test_a_three_item_tx_is_written_back_with_its_flag() -> None:
    """What Haskell writes is not what it read: ``toCBORForMempoolSubmission``."""
    (row,) = [r for r in PROBES if r["name"] == "tx: 3-element"]
    raw = _row_bytes(row)
    tx = _decode(raw)
    out = g.encode_gentx(tx)
    assert out != raw and out == encode_ns(
        6, encode_serialised(bytes.fromhex(row["haskell"]["reencode"]))
    )
    assert _decode(out).tx_id == tx.tx_id


@pytest.mark.parametrize("name", ["GenTxId_Shelley", "GenTxId_Babbage", "GenTxId_Dijkstra"])
def test_other_eras_gentxids_round_trip(name: str) -> None:
    """``DecCBOR TxId`` is the same in every Shelley-based era (``fromEraCBOR @era``)."""
    raw = _require(N2N / name).read_bytes()
    assert g.encode_gentxid(decode_full(0, "GenTxId", g.decode_gentxid, raw)) == raw


def test_byron_gentx_waits_on_its_owner() -> None:
    """Byron's ``GenTx`` codec is the Byron ledger's (M7.4.27, DEFER-LOW)."""
    with pytest.raises(ByronBlockNotSupported):
        _decode(_require(N2N / "GenTx_Byron").read_bytes())


def test_byron_gentxid_is_decode_byron_gen_tx_id() -> None:
    """``decodeByronGenTxId`` (Byron/Ledger/Mempool.hs:365-386), ported in m7.8.7d.

    ``enforceSize "GenTxId (ByronBlock cfg)" 2``, a ``Word8`` tag 0 to 3, then a
    32-byte ``AbstractHash``; anything else fails.
    """
    raw = _require(N2N / "GenTxId_Byron").read_bytes()
    txid = decode_full(0, "GenTxId", g.decode_gentxid, raw)
    assert (txid.era_index, txid.byron_tag) == (0, 0)
    assert g.encode_gentxid(txid) == raw
    h = raw[-32:]
    for bad in (
        b"\x82\x00\x83\x00\x58\x20" + h + b"\x00",  # three items
        b"\x82\x00\x82\x04\x58\x20" + h,  # tag 4
        b"\x82\x00\x82\x00\x58\x1f" + h[:31],  # 31 bytes
    ):
        with pytest.raises(DecoderError):
            decode_full(0, "GenTxId", g.decode_gentxid, bad)


def test_every_shelley_based_era_is_registered() -> None:
    """m7.1.13a (Conway), m7.1.15a (Shelley to Babbage) and m7.1.13b (Dijkstra)."""
    assert sorted(g._ERAS) == list(range(1, 8))
    assert not UNREGISTERED


@pytest.mark.parametrize("index", range(1, 8))
def test_an_unregistered_era_names_its_owner(index: int, monkeypatch) -> None:
    """With its codec removed, an era is no verdict: ``NotImplementedError`` naming the owner."""
    monkeypatch.delitem(g._ERAS, index)
    inner = _require(N2N / "GenTx_Conway").read_bytes()[4:]
    owner = g._OWNER[index].split()[0]
    with pytest.raises(NotImplementedError, match=owner):
        _decode(b"\x82" + bytes([index]) + b"\xd8\x18" + inner)
    conway = _decode(_require(N2N / "GenTx_Conway").read_bytes()) if index != 6 else None
    if conway is not None:
        with pytest.raises(NotImplementedError, match=owner):
            g.rematch_gentx(conway, index)


# --- 3. a live node's frames --------------------------------------------------------------


def test_a_live_node_closed_on_exactly_the_gentxs_vibe_cannot_decode() -> None:
    """The node closed the N2C connection on every 63-byte-signature GenTx and passed the
    controls to its mempool; vibe's decode fails on exactly those (a codec error, which
    ends the connection, never ``MsgRejectTx``).
    """
    rows = vectors.n2c_submit_rows()
    assert len(rows) == 12
    for r in rows:
        frame = bytes.fromhex(r["sent_hex"])
        assert frame[:2] == b"\x82\x00"  # MsgSubmitTx
        closed = r["node"]["outcome"] == "connection_closed"
        try:
            tx = _decode(frame[2:])
        except DecoderError:
            assert closed, r["label"]
        else:
            assert not closed, r["label"]
            assert tx.tx_id.hex() == r["txid"], r["label"]


# --- 4. the registry ----------------------------------------------------------------------


def test_one_registration_per_era() -> None:
    with pytest.raises(ValueError, match="already registered"):
        g.register_gentx_era(6, lambda d: None, lambda tx: b"")
    for index in (0, 8, -1):
        with pytest.raises(ValueError):
            g.register_gentx_era(index, lambda d: None, lambda tx: b"")


def test_eras_out_of_range() -> None:
    with pytest.raises(ValueError):
        g.GenTx(8, TxId(bytes(32)), None)
    with pytest.raises(ValueError):
        g.rematch_gentx(_decode(_require(N2N / "GenTx_Conway").read_bytes()), 8)


# --- 5. matchTx ---------------------------------------------------------------------------


def test_rematch_in_the_same_era_is_the_identity() -> None:
    tx = _decode(_require(N2N / "GenTx_Conway").read_bytes())
    assert g.rematch_gentx(tx, 6) is tx


def test_rematch_round_trips_the_payload() -> None:
    """``ser`` decodes in Conway again with the same TxId (what a Babbage tx's ``de``
    would do once Babbage registers).
    """
    tx = _decode(_require(N2N / "GenTx_Conway").read_bytes())
    ser = g.encode_gentx_payload(tx)
    assert ser == _require(N2N / "GenTx_Conway").read_bytes()[2:]
    again = decode_full(0, "GenTx", lambda d: g.decode_gentx_in_era(6, d), ser)
    assert again.tx_id == tx.tx_id and again.era_index == 6


def test_byron_never_matches_a_shelley_based_era() -> None:
    """``GenTx_Byron``'s ``toCBOR`` is ``[tag, payload]`` (MempoolPayload.hs:71-79): every
    Shelley-based ``fromCBOR`` refuses its first token (``decodeTag``), so ``de`` gives
    ``Nothing``; and Byron's ``enforceSize "MempoolPayload" 2`` refuses tag 24.
    """
    byron = _require(N2N / "GenTx_Byron").read_bytes()
    assert byron[:2] == b"\x82\x00" and byron[2] == 0x82
    txid = decode_full(
        0, "GenTxId", g.decode_gentxid, _require(N2N / "GenTxId_Conway").read_bytes()
    )
    btx = g.GenTx(0, txid.tx_id, byron[2:])
    for target in range(1, 8):
        assert g.rematch_gentx(btx, target) is None, target
    conway = _decode(_require(N2N / "GenTx_Conway").read_bytes())
    assert g.rematch_gentx(conway, 0) is None


@pytest.mark.parametrize("target", range(1, 8))
def test_a_byron_gentx_vibe_cannot_encode_is_still_a_mismatch(target: int) -> None:
    """A Byron ``GenTx`` holding a decoded value (not its bytes) cannot be re-encoded
    before M7.4.27, but ``matchTx``'s ``de`` needs no bytes to fail: Byron's ``toCBOR``
    is ``[tag, payload]`` and every Shelley-based ``fromCBOR`` refuses the list at its
    first token (InjectTxs.hs:216-246). ``MismatchEraInfo``, not ``ByronBlockNotSupported``,
    and the same the other way round.
    """
    btx = g.GenTx(0, TxId(bytes(32)), object())
    with pytest.raises(ByronBlockNotSupported):
        g.encode_gentx_payload(btx)
    assert g.rematch_gentx(btx, target) is None
    assert g.rematch_gentx(g.GenTx(target, TxId(bytes(32)), object()), 0) is None


class _Fake:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def tx_id(self) -> TxId:
        return TxId(hashlib.blake2b(self.raw, digest_size=32).digest())


def _fake_decoder(d: Any) -> _Fake:
    # The target era's ``eraProtVerLow`` (Babbage 7; the stand-in Conway's 9).
    assert int(d.version) in (7, 9), d.version
    _, raw = d.with_slice(lambda d: d.skip_well_formed())  # type: ignore[attr-defined]
    if raw == b"\xf4":
        d.fail("false is refused")
    return _Fake(raw)


@pytest.fixture
def fake_babbage(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stand-in Babbage codec (one CBOR item; ``false`` refused), for ``de``'s branches."""
    monkeypatch.setitem(g._ERAS, 5, g._EraCodec(_fake_decoder, lambda tx: tx.raw))


@pytest.mark.usefixtures("fake_babbage")
def test_rematch_decodes_in_the_target_era(monkeypatch: pytest.MonkeyPatch) -> None:
    """``de``: the source era's ``toCBOR``, the target era's ``fromCBOR``, no bytes left."""
    monkeypatch.setitem(g._ERAS, 6, g._EraCodec(_fake_decoder, lambda tx: tx.raw))
    src = g.GenTx(6, TxId(bytes(32)), _Fake(b"\x80"))
    out = g.rematch_gentx(src, 5)
    assert out is not None and out.era_index == 5 and out.tx.raw == b"\x80"  # type: ignore[attr-defined]
    assert out.tx_id == _Fake(b"\x80").tx_id()
    # The target decoder fails: MismatchEraInfo.
    assert g.rematch_gentx(g.GenTx(6, TxId(bytes(32)), _Fake(b"\xf4")), 5) is None
    # The target decoder leaves bytes inside tag 24: MismatchEraInfo.
    assert g.rematch_gentx(g.GenTx(6, TxId(bytes(32)), _Fake(b"\x80\x80")), 5) is None


# --- 6. mutation checks: each key branch, broken on purpose ----------------------------------


def _failures(rows: list[dict]) -> int:
    bad = 0
    for r in rows:
        try:
            _check(_row_bytes(r), r)
        except AssertionError, DecoderError, NotImplementedError, TypeError:
            bad += 1
    return bad


def _plain_definite(d: Any) -> bytes:
    return d.decode_bytes_def_or_indef()


class _WholeTxId:
    """A ``GenTx`` whose TxId is taken over the re-encoded transaction, not the body."""

    def __init__(self, era_index: int, tx: Any) -> None:
        self.era_index, self.tx = era_index, tx
        self.tx_id = TxId(hashlib.blake2b(tx.to_cbor(), digest_size=32).digest())


MUTANTS: dict[str, tuple[Any, str, Any]] = {
    "the leftover inside tag 24 accepted": (
        g,
        "_from_serialised",
        lambda d, era, dec, payload: dec(VersionedDecoder(payload, g._era_version(era))),
    ),
    "the inner decode at version 12": (g, "_era_version", lambda era: g.Version(12)),
    "tag 24 not required": (
        g,
        "decode_serialised",
        lambda d: (d.decode_tag(), _plain_definite(d))[1],
    ),
    "the TxId over the whole tx": (g, "GenTx", lambda i, _txid, tx: _WholeTxId(i, tx)),
}


@pytest.mark.parametrize("mutant", list(MUTANTS))
def test_mutants_are_caught(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = PROBES + MUTATION_ROWS[:300]
    assert _failures(rows) == 0
    module, name, replacement = MUTANTS[mutant]
    monkeypatch.setattr(module, name, replacement)
    assert _failures(rows) > 0, mutant
