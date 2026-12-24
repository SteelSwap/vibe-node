"""Real 11.2.4 LedgerDB snapshots decode into our state and re-encode byte for byte (m7.4.19).

Inputs:

* the two db-analyser 11.2.4 LedgerDB V2 snapshots of the Conway devnet
  (``tests/conformance/vectors/ledger/devnet-conway*/snapshot``, m7.0.10), each a
  ``state`` file (``[1, ExtLedgerState]``) and a ``tables`` file (``[UTxO map]``);
* the Haskell oracle's digests of the first one (``apply_tx.meta.json``
  ``snapshot_digests``, ledger-oracle 11.2.4, pinned image in its ``oracle`` key):
  ``ext_ledger_state_sha256`` (the ``state`` file as Haskell re-encodes it), the
  UTxO size, the current pparams, ``nesPd``, the Praos state, the gov state hash,
  the tip;
* Haskell-written MemPack ``TxOut`` bytes from a preview tables file
  (``golden/tx_out_mempack_preview.json``) for the table properties;
* optionally a preview snapshot written by an 11.2.4 node, named by
  ``VIBE_PREVIEW_SNAPSHOT`` (a snapshot directory; not in the repository).

Haskell: ``readExtLedgerState``/``writeExtLedgerState`` and ``encodeL``/
``decodeLBackwardsCompatible`` (Storage/LedgerDB/Snapshots.hs:383-414, 461-512),
``valuesMKEncoder``/``valuesMKDecoder`` (Ledger/Tables.hs:276-292), the Cardano
``SerializeTablesWithHint`` (Cardano/Ledger.hs:187-255); the codec under test is
``vibe.cardano.consensus.shelley.snapshot_codec``.
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
)
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, iter_tables
from vibe.cardano.consensus.protocol.praos import encode_praos_state
from vibe.cardano.consensus.shelley import snapshot_codec as sc
from vibe.cardano.consensus.shelley.ledger import GovStateNotDecoded
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.state_codec import dec_credential, enc_pool_distr
from vibe.cardano.ledger.core.tx_in import TxId, TxIn
from vibe.cardano.ledger.core.tx_out import CompactTxOut, TxOutEra
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
LEDGER_VECTORS = REPO / "tests/conformance/vectors/ledger"
SNAPSHOTS = {
    "devnet-1349": LEDGER_VECTORS / "devnet-conway/snapshot/1349_db-analyser",
    "devnet-1358": LEDGER_VECTORS / "devnet-conway-n2c/snapshot/1358_db-analyser",
}
CHAINS = {
    "devnet-1349": LEDGER_VECTORS / "devnet-conway/chain.json",
    "devnet-1358": LEDGER_VECTORS / "devnet-conway-n2c/chain.json",
}
ORACLE_META = LEDGER_VECTORS / "apply_tx.meta.json"
PREVIEW_TX_OUTS = Path(__file__).parent / "golden/tx_out_mempack_preview.json"

if not all(p.is_dir() for p in SNAPSHOTS.values()):
    pytest.skip("m7.0.10 ledger snapshot vectors not present", allow_module_level=True)


def _files(name: str) -> tuple[bytes, bytes]:
    d = SNAPSHOTS[name]
    return (d / "state").read_bytes(), (d / "tables").read_bytes()


# ---------------------------------------------------------------------------
# Leaf stand-ins for the typed governance state
# ---------------------------------------------------------------------------


class _Opaque:
    """A foreign leaf kept as its exact bytes (its owner's codec has not landed)."""

    __slots__ = ("raw",)

    def __init__(self, raw: bytes) -> None:
        self.raw = raw


def _opaque(d: Decoder) -> _Opaque:
    return _Opaque(bytes(d.with_slice(lambda d: d.skip_term())[1]))  # type: ignore[attr-defined]


@pytest.fixture
def gov_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    """The three ``_wire`` leaves that are still stubs, by stand-ins.

    * credentials (m7.1.4): m7.4.4's port of ``DecCBOR (Credential kr)``
      (``state_codec.dec_credential``, Credential.hs:327-344), already checked
      against every consensus and ledger-api golden; ``_wire.enc_credential`` is real;
    * ``DRepState`` (m7.1.0b) and ``ProposalProcedure`` (m7.1.9): opaque byte
      slices written back verbatim.

    Everything m7.4.3 owns is decoded and re-encoded for real.
    """
    monkeypatch.setattr(_wire, "dec_credential", lambda d: dec_credential(d, None))
    monkeypatch.setattr(_wire, "dec_drep_state", _opaque)
    monkeypatch.setattr(_wire, "enc_drep_state", lambda s: s.raw)
    monkeypatch.setattr(_wire, "dec_proposal_procedure", _opaque)
    monkeypatch.setattr(_wire, "enc_proposal_procedure", lambda s: s.raw)


# ---------------------------------------------------------------------------
# The state file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(SNAPSHOTS))
def test_state_file_decodes_and_re_encodes_byte_for_byte(name: str) -> None:
    """``[1, ExtLedgerState]``: a Conway telescope, the Haskell tip, the same bytes back."""
    state, _ = _files(name)
    assert sc.snapshot_encoding_version(state) == sc.SNAPSHOT_ENCODING_VERSION1
    ext = sc.decode_snapshot_state(state)
    assert ext.ledger_state.era == CardanoEra.CONWAY
    assert len(ext.ledger_state.past) == CardanoEra.CONWAY
    shelley = sc.current_shelley_ledger_state(ext.ledger_state)
    chain = json.loads(CHAINS[name].read_text())
    tip = shelley.shelley_ledger_tip
    assert tip is not None
    assert (tip.shelley_tip_slot_no, tip.shelley_tip_hash.hex()) == (
        chain["tip_slot"],
        chain["tip_hash"],
    )
    # EmptyMK: the UTxO is in the tables file (A2).
    assert not shelley.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo
    assert isinstance(
        shelley.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state,
        UndecodedGovState,
    )
    assert ext.peras_state == bytes.fromhex("828301808080")  # defaultPerasState
    assert sc.encode_snapshot_state(ext) == state


@pytest.mark.parametrize("name", list(SNAPSHOTS))
def test_state_file_decodes_from_a_read_only_mmap(name: str) -> None:
    """A snapshot is decoded in place from a read-only ``mmap`` (no copy of the file)."""
    path = SNAPSHOTS[name] / "state"
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        assert sc.snapshot_encoding_version(m) == 1
        ext = sc.decode_snapshot_state(m)
    assert sc.encode_snapshot_state(ext) == path.read_bytes()


@pytest.mark.parametrize("name", list(SNAPSHOTS))
def test_state_file_streams_into_the_state_store(name: str, tmp_path: Path) -> None:
    """Decision A3: the large maps load into the sqlite ``StateStore``; the same bytes come back."""
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS
    from vibe.cardano.ledger.state_store.store import StateStore

    state, _ = _files(name)
    with StateStore.open(tmp_path) as store:
        ext = sc.decode_snapshot_state(state, store=store)
        assert store.count_rows(ACCOUNTS, b"") > 0
        assert sc.encode_snapshot_state(ext) == state


def test_a_failed_state_decode_leaves_the_store_as_it_was(tmp_path: Path) -> None:
    """The whole file is one atomic load: a failure after the ``NewEpochState`` changes nothing.

    The second file's accounts differ from the first's; it fails only at its trailing
    byte, after its ``NewEpochState`` (and its accounts) have been read.
    """
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS
    from vibe.cardano.ledger.state_store.store import StateStore

    state, _ = _files("devnet-1349")
    other, _ = _files("devnet-1358")
    with StateStore.open(tmp_path) as store:
        sc.decode_snapshot_state(state, store=store)
        before = dict(store.anchor_map(ACCOUNTS).items())
        with pytest.raises(DecoderErrorLeftover):
            sc.decode_snapshot_state(other + b"\x00", store=store)
        assert dict(store.anchor_map(ACCOUNTS).items()) == before
        sc.decode_snapshot_state(other, store=store)
        assert dict(store.anchor_map(ACCOUNTS).items()) != before


@pytest.mark.parametrize("name", list(SNAPSHOTS))
def test_tables_file_decodes_and_re_encodes_byte_for_byte(name: str) -> None:
    """``[UTxO map]`` of MemPack ``TxIn``/``TxOut``, read with the state as the hint."""
    state, tables = _files(name)
    ext = sc.decode_snapshot_state(state)
    utxo = sc.decode_snapshot_tables(ext.ledger_state, tables)
    assert utxo.tables_size == 9
    assert sc.encode_snapshot_tables(ext.ledger_state, utxo) == tables


def test_snapshot_equals_the_haskell_oracle_digests() -> None:
    """Every part of the decoded snapshot against the 11.2.4 oracle's ``digests`` of it.

    The oracle loaded the same snapshot (``load_snapshot``: ``openStateRefFromSnapshot``
    and ``readAll`` of the tables, V2/InMemory.hs:231-275) and answered ``digests``
    (infra/ledger-oracle/README.md); the answers are frozen in ``apply_tx.meta.json``.
    ``utxo_sha256`` hashes ``EncCBOR (UTxO era)``, whose ``TxOut`` is the CBOR form
    m7.1.8 owns, so the UTxO is compared by size here and byte for byte with the
    tables file above.
    """
    meta = json.loads(ORACLE_META.read_text())
    assert meta["chain"]["snapshot"] == SNAPSHOTS["devnet-1349"].name
    want = meta["snapshot_digests"]
    state, tables = _files("devnet-1349")
    ext = sc.decode_snapshot_state(state)
    shelley = sc.current_shelley_ledger_state(ext.ledger_state)
    nes = shelley.shelley_ledger_state

    assert (
        hashlib.sha256(sc.encode_snapshot_state(ext)).hexdigest()
        == (want["ext_ledger_state_sha256"])
    )
    tip = shelley.shelley_ledger_tip
    assert tip is not None
    assert (tip.shelley_tip_slot_no, tip.shelley_tip_hash.hex()) == (
        want["tip_slot"],
        want["tip_hash"],
    )
    assert nes.nes_el == want["epoch"]
    assert sc.decode_snapshot_tables(ext.ledger_state, tables).tables_size == want["utxo_size"]
    e = Enc(9)
    enc_pool_distr(e, nes.nes_pd)
    assert e.result().hex() == want["pool_distr_cbor"]
    praos = ext.header_state.header_state_chain_dep.current.current_state
    assert encode_praos_state(praos).hex() == want["praos_state_cbor"]
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert hashlib.sha256(gov.raw).hexdigest() == want["gov_state_sha256"]


def test_typed_gov_state_equals_the_haskell_oracle(gov_leaves: None) -> None:
    """The Conway ``GovState`` typed (m7.4.3): Haskell's gov-state hash and current pparams.

    Re-encoding the typed ``ConwayGovState`` gives the bytes the oracle hashed, its
    ``cgsCurPParams`` (m7.4.2's ``ConwayPParams``) the oracle's ``pparams_cbor``
    (``GetCurrentPParams``' value), and the whole ``state`` file round-trips.
    """
    want = json.loads(ORACLE_META.read_text())["snapshot_digests"]
    state, _ = _files("devnet-1349")
    ext = sc.decode_snapshot_state(state, typed_gov=True)
    nes = sc.current_shelley_ledger_state(ext.ledger_state).shelley_ledger_state
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert isinstance(gov, ConwayGovState)
    assert gov.cgs_cur_pparams.to_cbor().hex() == want["pparams_cbor"]
    from vibe.cardano.ledger.eras.conway.governance.state import encode_conway_gov_state

    assert hashlib.sha256(encode_conway_gov_state(gov)).hexdigest() == want["gov_state_sha256"]
    assert sc.encode_snapshot_state(ext) == state


@pytest.mark.parametrize("name", list(SNAPSHOTS))
def test_typed_gov_state_round_trips(name: str, gov_leaves: None) -> None:
    state, _ = _files(name)
    assert sc.encode_snapshot_state(sc.decode_snapshot_state(state, typed_gov=True)) == state


@pytest.mark.parametrize("name", list(SNAPSHOTS))
def test_typed_gov_state_without_stand_ins(name: str) -> None:
    """The fully typed decode: strict-xfail until m7.1.4, m7.1.0b and m7.1.9 land.

    Registered in tests/conformance/divergences/ledger-state.toml; the last of those
    owners to land sees the XPASS and deletes the entry.
    """
    state, _ = _files(name)
    ext = sc.decode_snapshot_state(state, typed_gov=True)
    assert sc.encode_snapshot_state(ext) == state


def test_typed_gov_state_is_conway_only() -> None:
    """``ShelleyGovState`` (Shelley..Babbage) has no typed decoder: a typed error, not a guess."""
    state, _ = _files("devnet-1349")
    shelley = sc.current_shelley_ledger_state(sc.decode_snapshot_state(state).ledger_state)
    with pytest.raises(GovStateNotDecoded):
        sc.with_typed_gov_state(CardanoEra.BABBAGE, shelley)


# ---------------------------------------------------------------------------
# Snapshot encoding version (decodeLBackwardsCompatible)
# ---------------------------------------------------------------------------


def _with_version(state: bytes, version: int) -> bytes:
    assert state[:2] == b"\x82\x01"
    return (
        b"\x82" + bytes([version]) + state[2:]
        if version < 24
        else b"\x82\x18" + bytes([version]) + state[2:]
    )


@pytest.mark.parametrize("version", [2, 0, 255])
def test_unknown_encoding_version_fails_loudly(version: int) -> None:
    """11.3's v2 (or any version but 1) is ``UnknownVersion``, a typed error, never a decode."""
    state, _ = _files("devnet-1349")
    data = _with_version(state, version)
    for f in (sc.snapshot_encoding_version, sc.decode_snapshot_state):
        with pytest.raises(sc.UnknownSnapshotEncodingVersion) as err:
            f(data)  # type: ignore[operator]
        assert err.value.version == version
        assert err.value.message == f"UnknownVersion {version}"
        assert err.value.offset == (2 if version < 24 else 3)


@settings(max_examples=60, deadline=None, derandomize=True)
@given(st.integers(min_value=0, max_value=255).filter(lambda v: v != 1))
def test_every_other_version_is_refused(version: int) -> None:
    state, _ = _files("devnet-1349")
    with pytest.raises(sc.UnknownSnapshotEncodingVersion):
        sc.decode_snapshot_state(_with_version(state, version))


def test_a_non_canonical_version_word_is_version_1() -> None:
    """``decodeWord8`` is cborg's non-canonical decoder: ``18 01`` is version 1.

    ``Serialise VersionNumber`` decodes with ``decodeWord8`` (Versioned.hs:35-37),
    which accepts any width of a value up to 255; ``encodeL`` writes it back as
    ``01``.
    """
    state, _ = _files("devnet-1349")
    data = b"\x82\x18\x01" + state[2:]
    assert sc.snapshot_encoding_version(data) == 1
    assert sc.encode_snapshot_state(sc.decode_snapshot_state(data)) == state


@pytest.mark.parametrize(
    ("start", "shown", "offset"),
    [
        (b"\xa0", "Nothing", 0),  # a map: not a list
        (b"\x9f\x01\xff", "Nothing", 0),  # an indefinite list: the hook gets Nothing
        (b"\x84\x01\x02\x03\x04", "Just 4", 1),
        (b"\x81\x01", "Just 1", 1),
        (b"\x80", "Just 0", 1),
    ],
)
def test_invalid_start(start: bytes, shown: str, offset: int) -> None:
    """``decodeSnapshotBackwardsCompatible: invalid start <show mbListLen>`` (Snapshots.hs:508-511)."""
    with pytest.raises(sc.InvalidSnapshotStart) as err:
        sc.decode_snapshot_state(start)
    assert err.value.message == f"decodeSnapshotBackwardsCompatible: invalid start {shown}"
    assert err.value.offset == offset


def test_old_format_is_read_and_re_encoded_as_version_1() -> None:
    """``decodeOldFormat (Just 3)``: ``[WithOrigin RealPoint, chainLength, l]``, tip and length dropped.

    ``encodeL`` always writes version 1, so the re-encoding is the versioned file.
    """
    state, _ = _files("devnet-1349")
    chain = json.loads(CHAINS["devnet-1349"].read_text())
    point = b"\x81\x82" + b"\x19" + chain["tip_slot"].to_bytes(2, "big")
    point += b"\x58\x20" + bytes.fromhex(chain["tip_hash"])
    for tip in (point, b"\x80"):  # NotOrigin, Origin
        old = b"\x83" + tip + b"\x18\x42" + state[2:]
        assert sc.snapshot_encoding_version(old) is None
        assert sc.encode_snapshot_state(sc.decode_snapshot_state(old)) == state


@pytest.mark.parametrize(
    "start",
    [
        b"\x83\x82\x01\x02",  # WithOrigin of two elements (decodeMaybe's unknown tag)
        b"\x83\x81\x83\x01\x02\x03",  # a RealPoint of three fields
        b"\x83\x80\x40",  # a chain length that is not a Word64
        b"\x82\x19\x01\x00",  # a version that is not a Word8
    ],
)
def test_a_broken_envelope_is_a_read_failure(start: bytes) -> None:
    """Every other envelope failure is a ``DeserialiseFailure`` with the file offset.

    In Haskell they are ``fail``/``cborError`` inside the snapshot decoder, so
    ``readIncremental`` returns ``ReadFailed (DecoderErrorDeserialiseFailure "" err)``
    (``ReadSnapshotFailed``), never an exception of another kind.
    """
    for f in (sc.snapshot_encoding_version, sc.decode_snapshot_state):
        with pytest.raises(DecoderErrorDeserialiseFailure) as err:
            f(start)  # type: ignore[operator]
        assert type(err.value) is DecoderErrorDeserialiseFailure
        assert err.value.label == ""
        assert 0 < err.value.offset <= len(start)


def test_trailing_bytes_are_an_error() -> None:
    """``readIncremental``'s ``TrailingBytes`` (Util/CBOR.hs:198-226)."""
    state, _ = _files("devnet-1349")
    with pytest.raises(DecoderErrorLeftover):
        sc.decode_snapshot_state(state + b"\x00")


# ---------------------------------------------------------------------------
# ExtLedgerState length (decodeExtLedgerState)
# ---------------------------------------------------------------------------


def test_two_field_ext_ledger_state_gets_the_default_peras_state() -> None:
    """A pre-Peras ``[ledger, headerState]`` is read with ``defaultPerasState``.

    Haskell writes it back with three fields (Extended.hs:411-438, 465-505), so the
    re-encoding is the 11.2.4 file.
    """
    state, _ = _files("devnet-1349")
    peras = bytes.fromhex("828301808080")
    assert state[2] == 0x83 and state.endswith(peras)
    two = state[:2] + b"\x82" + state[3 : -len(peras)]
    ext = sc.decode_snapshot_state(two)
    assert ext.peras_state is None
    assert sc.encode_snapshot_state(ext) == state


def test_other_ext_ledger_state_lengths_fail_after_the_header_state() -> None:
    """Any other length fails, after the ledger and header state are read (Extended.hs:483-491)."""
    state, _ = _files("devnet-1349")
    four = state[:2] + b"\x84" + state[3:] + b"\x00"
    with pytest.raises(DecoderErrorDeserialiseFailure, match="unexpected list length: 4"):
        sc.decode_snapshot_state(four)
    # A broken ledger state fails before the length is looked at.
    broken = state[:2] + b"\x84" + b"\x80" + state[4:]
    with pytest.raises(DecoderErrorDeserialiseFailure) as err:
        sc.decode_snapshot_state(broken)
    assert "unexpected list length" not in str(err.value)
    # Offsets are the file's, as readIncremental reports them: the telescope's
    # empty list header is byte 3, the failure after it at byte 4.
    assert (err.value.offset, err.value.message) == (
        4,
        "decodeTelescope: invalid telescope length 0",
    )


def test_a_malformed_ann_tip_is_refused() -> None:
    """``decodeWithOrigin`` of the tip: a 2-element list is ``DecoderErrorUnknownTag "Maybe" 2``.

    Haskell: ``decodeHeaderState`` reads the tip with ``Util.CBOR.decodeWithOrigin``
    = cardano-binary ``decodeMaybe`` (HeaderValidation.hs:742-750, Util/CBOR.hs:347-348).
    The strip keeps the ``WithOrigin AnnTip`` as one well-formed term, so it accepts
    this file today: a strict xfail until 3.14's typed ``HeaderState`` decoder
    replaces the strip (tests/conformance/divergences/ledger-state.toml).
    """
    state, _ = _files("devnet-1349")
    tip = sc.decode_snapshot_state(state).header_state.header_state_tip
    assert state.count(tip) == 1
    i = state.index(tip)
    with pytest.raises(DecoderErrorDeserialiseFailure):
        sc.decode_snapshot_state(state[:i] + b"\x82\x00\x00" + state[i + len(tip) :])


def test_a_malformed_peras_state_is_refused() -> None:
    """``decodePerasState`` reads ``decodeListLenOf 2`` (Ledger/Peras.hs:90-101): ``[0]`` fails.

    The strip keeps the ``PerasState`` as one well-formed term, so it accepts this
    file today: a strict xfail until 3.14 decodes it with the typed
    ``decode_peras_state`` (tests/conformance/divergences/ledger-state.toml).
    """
    state, _ = _files("devnet-1349")
    peras = bytes.fromhex("828301808080")
    assert state.endswith(peras)
    with pytest.raises(DecoderErrorDeserialiseFailure):
        sc.decode_snapshot_state(state[: -len(peras)] + b"\x81\x00")


def test_typed_gov_refuses_a_malformed_gov_state() -> None:
    """With ``typed_gov=True`` a ``GovState`` that is not a ``ConwayGovState`` record fails.

    ``DecShareCBOR (ConwayGovState era)`` opens with ``decodeRecordNamedT "ConwayGovState" (const 7)``
    (cardano-ledger 8af7a3a9 Conway/Governance.hs:341-356);
    a bare ``0`` is refused, as Haskell refuses it. The default (undecoded) path
    accepts any well-formed term there (docs/specs/gaps/storage.md).
    """
    state, _ = _files("devnet-1349")
    nes = sc.current_shelley_ledger_state(sc.decode_snapshot_state(state).ledger_state)
    gov = nes.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw
    assert state.count(gov) == 1
    i = state.index(gov)
    bad = state[:i] + b"\x00" + state[i + len(gov) :]
    with pytest.raises(DecoderErrorDeserialiseFailure):
        sc.decode_snapshot_state(bad, typed_gov=True)


# ---------------------------------------------------------------------------
# The tables file (valuesMKDecoder / valuesMKEncoder)
# ---------------------------------------------------------------------------


def _preview_tx_outs() -> list[bytes]:
    return [bytes.fromhex(v["tx_out"]) for v in json.loads(PREVIEW_TX_OUTS.read_text())["vectors"]]


def _bstr(b: bytes) -> bytes:
    """A definite CBOR byte string (lengths below 65536)."""
    n = len(b)
    head = (
        bytes([0x40 + n])
        if n < 24
        else b"\x58" + bytes([n])
        if n < 256
        else b"\x59" + n.to_bytes(2, "big")
    )
    return head + b


def _conway_ledger() -> object:
    state, _ = _files("devnet-1349")
    return sc.decode_snapshot_state(state).ledger_state


def test_tables_key_is_mem_pack_only() -> None:
    """``decodeMemPack`` keys: a CBOR ``[txid, ix]`` key is rejected (Cardano/Ledger.hs:255).

    Inside ``UTxOState`` the ``DecShareCBOR TxIn`` alternative accepts it; the table
    decoder has none.
    """
    ledger = _conway_ledger()
    out = _preview_tx_outs()[0]
    cbor_key = b"\x82\x58\x20" + b"\x11" * 32 + b"\x00"
    bad = b"\x81\xa1" + cbor_key + _bstr(out)
    with pytest.raises(DecoderErrorDeserialiseFailure):
        sc.decode_snapshot_tables(ledger, bad)  # type: ignore[arg-type]
    short_key = b"\x81\xa1\x41\x00" + _bstr(out)
    with pytest.raises(DecoderErrorDeserialiseFailure, match="TxIn"):
        sc.decode_snapshot_tables(ledger, short_key)  # type: ignore[arg-type]


def test_tables_key_index_is_big_endian() -> None:
    """The table key is consensus's ``BigEndianTxIn``, not the ledger's ``MemPack TxIn``.

    ``packM (BigEndianTxIx (TxIx w)) = packM (byteSwap16 w)`` so that the packed
    bytes sort as ``Ord TxIn`` does (ouroboros-consensus-cardano
    Shelley/Ledger/Ledger.hs:329-354; ``type instance TxIn (ShelleyBlock proto era)
    = BigEndianTxIn``, :356). The ledger's own ``MemPack TxIn`` (``pack_tx_in``) is
    little-endian. Index 1 is ``00 01``, index 256 ``01 00``, and in a file
    ``(t, 1)`` comes before ``(t, 256)``.
    """
    ledger = _conway_ledger()
    one, other = _preview_tx_outs()[:2]
    t = b"\x22" * 32
    data = (
        b"\x81\xa2" + _bstr(t + b"\x00\x01") + _bstr(one) + _bstr(t + b"\x01\x00") + _bstr(other)
    )
    utxo = sc.decode_snapshot_tables(ledger, data)  # type: ignore[arg-type]
    got = [(bytes(k.tx_id), k.index, v.mempack()) for k, v in iter_tables(utxo)]
    assert got == [(t, 1, one), (t, 256, other)]
    assert sc.encode_snapshot_tables(ledger, utxo) == data  # type: ignore[arg-type]


def test_tables_reject_a_duplicate_key_at_conway() -> None:
    """``decodeMap`` at Conway's ``eraProtVerLow`` 9 rejects a repeated key (Decoder.hs:810, 824-846)."""
    ledger = _conway_ledger()
    out = _preview_tx_outs()[0]
    entry = _bstr(b"\x11" * 32 + b"\x00\x00") + _bstr(out)
    with pytest.raises(DecoderErrorDeserialiseFailure):
        sc.decode_snapshot_tables(ledger, b"\x81\xa2" + entry + entry)  # type: ignore[arg-type]


def _at_era(ledger: object, era: CardanoEra) -> object:
    """``ledger`` with its telescope cut so that ``era`` is current (the tables hint reads only the era)."""
    return HardForkState(ledger.past[:era], ledger.current)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "era",
    [
        CardanoEra.SHELLEY,
        CardanoEra.ALLEGRA,
        CardanoEra.MARY,
        CardanoEra.ALONZO,
        CardanoEra.BABBAGE,
    ],
)
def test_tables_keep_the_last_duplicate_before_conway(era: CardanoEra) -> None:
    """Below version 9 ``decodeMap`` is ``Map.fromList``: a repeated key keeps its last value.

    ``decodeMapByKey`` (cardano-ledger 8af7a3a9 libs/cardano-ledger-binary
    Decoding/Decoder.hs:800-820): versions 2 to 8 decode the entries into a list and
    ``Map.fromList`` it, only 9 and later reject duplicates. The table is read at the
    era's ``eraProtVerLow`` (Shelley 2 … Babbage 7), so Haskell loads such a file
    and writes one entry back. The two outputs are Shelley-shaped (coin only).
    """
    ledger = _at_era(_conway_ledger(), era)
    outs = _preview_tx_outs()
    first, last = outs[2], outs[3]
    key = _bstr(b"\x11" * 32 + b"\x00\x00")
    data = b"\x81\xa2" + key + _bstr(first) + key + _bstr(last)
    utxo = sc.decode_snapshot_tables(ledger, data)  # type: ignore[arg-type]
    assert [v.mempack() for _, v in iter_tables(utxo)] == [last]
    assert sc.encode_snapshot_tables(ledger, utxo) == b"\x81\xa1" + key + _bstr(last)  # type: ignore[arg-type]


def test_tables_byte_strings_are_definite_before_version_12() -> None:
    """Keys and values are ``decodeMemPack`` = ``decodeByteArray``: definite only below 12.

    ``decodeByteArray`` takes an indefinite byte string from version 12 only
    (Decoder.hs:1379-1384); Conway's table is read at 9. ``DecShareCBOR TxOut``
    routes ``TypeBytesIndef`` to ``decodeMemPack`` too (Babbage/TxOut.hs:535-538),
    so an indefinite value fails there, not in the CBOR ``TxOut`` decoder.
    """
    ledger = _conway_ledger()
    out = _preview_tx_outs()[0]
    key = b"\x11" * 32 + b"\x00\x00"
    indef_key = b"\x5f" + _bstr(key[:32]) + _bstr(key[32:]) + b"\xff"
    indef_out = b"\x5f" + _bstr(out[:10]) + _bstr(out[10:]) + b"\xff"
    for data in (
        b"\x81\xa1" + indef_key + _bstr(out),
        b"\x81\xa1" + _bstr(key) + indef_out,
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure, match="expected bytes"):
            sc.decode_snapshot_tables(ledger, data)  # type: ignore[arg-type]


def test_tables_trailing_bytes_are_an_error() -> None:
    """``readIncremental``'s ``TrailingBytes`` for the ``tables`` file too (Util/CBOR.hs:198-226)."""
    _, tables = _files("devnet-1349")
    with pytest.raises(DecoderErrorLeftover):
        sc.decode_snapshot_tables(_conway_ledger(), tables + b"\x00")  # type: ignore[arg-type]


def test_tables_wrapper_is_a_list_of_one() -> None:
    """``decodeListLenOf 1`` (Tables.hs:291-292)."""
    ledger = _conway_ledger()
    for bad in (b"\xa0", b"\x82\xa0\xa0", b"\x80"):
        with pytest.raises(DecoderErrorDeserialiseFailure):
            sc.decode_snapshot_tables(ledger, bad)  # type: ignore[arg-type]


def test_byron_tables_are_an_empty_map() -> None:
    """A Byron tip writes ``encodeMapLen 0`` and reads no entries (Cardano/Ledger.hs:196, 221-226)."""
    ledger = _conway_ledger()
    byron = HardForkState((), Current(ledger.past[0].past_start, object()))  # type: ignore[attr-defined]
    assert sc.encode_snapshot_tables(byron, InMemoryUTxOTables({})) == b"\x81\xa0"  # type: ignore[arg-type]
    assert sc.decode_snapshot_tables(byron, b"\x81\xa0").tables_size == 0  # type: ignore[arg-type]


_TX_IDS = st.binary(min_size=32, max_size=32)
_INDICES = st.integers(min_value=0, max_value=0xFFFF)


@settings(max_examples=40, deadline=None, derandomize=True)
@given(
    st.dictionaries(
        st.tuples(_TX_IDS, _INDICES),
        st.integers(
            min_value=0, max_value=len(json.loads(PREVIEW_TX_OUTS.read_text())["vectors"]) - 1
        ),
        min_size=0,
        max_size=60,
    )
)
def test_tables_round_trip_any_utxo(entries: dict[tuple[bytes, int], int]) -> None:
    """Encode → decode → encode on Haskell-written outputs, keyed by any ``TxIn``.

    Covers the definite (≤ 23) and indefinite map headers (``variableMapLenEncoding``)
    and the ``Ord TxIn`` order: the MemPack key stores the index little-endian, so
    ordering by packed bytes would misplace indices from 256 on.
    """
    outs = _preview_tx_outs()
    ledger = _conway_ledger()
    utxo = {
        TxIn(TxId(tx_id), ix): CompactTxOut.from_mempack(outs[i], TxOutEra.CONWAY)  # type: ignore[arg-type]
        for (tx_id, ix), i in entries.items()
    }
    data = sc.encode_snapshot_tables(ledger, InMemoryUTxOTables(utxo))  # type: ignore[arg-type]
    assert data[0] == 0x81
    assert (data[1] == 0xBF) == (len(utxo) > 23)
    # The keys are written in Haskell's Ord TxIn order.
    d = VersionedDecoder(data, 9)
    d.decode_list_len()
    n = len(utxo)
    if n > 23:
        d.decode_map_len_indef()
    else:
        assert d.decode_map_len() == n
    written = []
    for _ in range(n):
        written.append(d.decode_bytes())
        d.decode_bytes()
    assert written == [bytes(k.tx_id) + k.index.to_bytes(2, "big") for k in sorted(utxo)]
    assert written == sorted(written)  # big-endian keys sort as Ord TxIn
    back = sc.decode_snapshot_tables(ledger, data)  # type: ignore[arg-type]
    assert back.read(utxo) == utxo and back.tables_size == n
    assert sc.encode_snapshot_tables(ledger, back) == data  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# A preview snapshot written by an 11.2.4 node (precondition P3; not in the repository)
# ---------------------------------------------------------------------------

PREVIEW = os.environ.get("VIBE_PREVIEW_SNAPSHOT")


@pytest.mark.skipif(
    PREVIEW is None, reason="VIBE_PREVIEW_SNAPSHOT names no 11.2.4 preview snapshot"
)
def test_preview_snapshot_round_trips() -> None:
    """The preview snapshot's ``state`` and ``tables`` decode and re-encode byte for byte."""
    d = Path(PREVIEW or "")
    with (d / "state").open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        ext = sc.decode_snapshot_state(m)
        assert sc.encode_snapshot_state(ext) == m[:]
    with (d / "tables").open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        utxo = sc.decode_snapshot_tables(ext.ledger_state, m)
        assert sc.encode_snapshot_tables(ext.ledger_state, utxo) == m[:]
