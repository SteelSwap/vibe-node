"""``decodeDiskExtLedgerState``, ``decodeHeaderState`` and the snapshot ``state`` file (m7.3.14a).

Evidence, all written by Haskell:

* ``golden/cardano/disk/{ExtLedgerState,ChainDepState,AnnTip}_<era>``
  (ouroboros-consensus-cardano at the 11.2.4 pin): the disk codecs round-trip
  byte for byte, and the header state inside each ``ExtLedgerState`` golden
  is the ``ChainDepState`` golden of the same example;
* the ``state`` file of a LedgerDB V2 snapshot that ``db-analyser`` of
  cardano-node 11.2.4 wrote on the Conway devnet
  (tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser):
  it decodes, its ledger tip and header-state tip are the snapshot's tip
  (``chain.json``: slot 1349 and its hash), and it re-encodes byte for byte;
* the envelope rules of ``decodeLBackwardsCompatible`` and ``Versioned``
  (Snapshots.hs:486-511, Versioned.hs:134-162): v1 and the pre-versioned
  format read, any other version fails with ``UnknownVersion``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
)
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported, CardanoEra
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.block import OneEraTipInfo
from vibe.cardano.consensus.header_validation import AnnTip
from vibe.cardano.consensus.ledger import extended
from vibe.cardano.consensus.ledger import snapshot as S
from vibe.cardano.consensus.ledger.extended import DEFAULT_PERAS_STATE
from vibe.cardano.consensus.protocol.praos import PraosState, encode_praos_state
from vibe.cardano.network.block import ORIGIN

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
DEVNET = ROOT / "tests/conformance/vectors/ledger/devnet-conway"
DEVNET_STATE = DEVNET / "snapshot/1349_db-analyser/state"
SHELLEY_BASED = ["Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway"]


def _read(path: Path) -> bytes:
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell evidence {path}: check out submodules")
        pytest.skip(f"{path.name} not checked out (git submodule update)")
    return path.read_bytes()


def _items(data: bytes) -> list[bytes]:
    r = CborReader(data)
    n = r.decode_list_len()
    out = []
    for _ in range(n):
        start = r.offset()
        r.skip_term()
        out.append(data[start : r.offset()])
    return out


# ---------------------------------------------------------------------------
# Disk goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_disk_ext_ledger_state_golden_round_trips(era: str) -> None:
    data = _read(DISK / f"ExtLedgerState_{era}")
    st = S.decode_disk_ext_ledger_state(data)
    assert st.ledger_state.era == CardanoEra[era.upper()]
    assert st.peras_state == DEFAULT_PERAS_STATE
    assert S.encode_disk_ext_ledger_state(st) == data
    # The contract entry points are the same codec (the CodecConfig is unused).
    assert (
        extended.encode_disk_ext_ledger_state(
            None, extended.decode_disk_ext_ledger_state(None, data)
        )
        == data
    )


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_header_state_of_the_golden_is_the_chain_dep_state_golden(era: str) -> None:
    """The examples' ``ExtLedgerState`` holds ``genesisHeaderState chainDepState``
    (Test/Consensus/Shelley/Examples.hs:213, :373): an ``Origin`` tip and the
    ``ChainDepState_<era>`` golden's value.
    """
    header_bytes = _items(_read(DISK / f"ExtLedgerState_{era}"))[1]
    hs = S.decode_header_state(header_bytes)
    assert hs.header_state_tip is ORIGIN
    assert sd.encode_disk_chain_dep_state(hs.header_state_chain_dep) == _read(
        DISK / f"ChainDepState_{era}"
    )
    assert S.encode_header_state(hs) == header_bytes


def test_header_state_with_the_ann_tip_golden() -> None:
    """``[[AnnTip_Conway], ChainDepState_Conway]``: a ``NotOrigin`` tip of the golden value."""
    tip, cds = _read(DISK / "AnnTip_Conway"), _read(DISK / "ChainDepState_Conway")
    data = b"\x82\x81" + tip + cds
    hs = S.decode_header_state(data)
    assert sd.encode_disk_ann_tip(hs.header_state_tip) == tip
    assert isinstance(hs.header_state_chain_dep.current.current_state, PraosState)
    assert S.encode_header_state(hs) == data


def test_header_state_rejects_what_haskell_rejects() -> None:
    cds = _read(DISK / "ChainDepState_Conway")
    tip = _read(DISK / "AnnTip_Conway")
    with pytest.raises(DecoderErrorDeserialiseFailure, match="HeaderState"):
        S.decode_header_state(b"\x83\x80" + cds + b"\x00")  # enforceSize "HeaderState" 2
    with pytest.raises(DecoderErrorDeserialiseFailure, match="Maybe"):
        S.decode_header_state(b"\x82\x82" + tip + tip + cds)  # decodeMaybe: a list of 2
    with pytest.raises(ByronBlockNotSupported):
        S.decode_header_state(b"\x82\x81" + _read(DISK / "AnnTip_Byron") + cds)
    with pytest.raises(DecoderErrorLeftover):
        S.decode_header_state(b"\x82\x80" + cds + b"\x00")


def test_typed_ann_tip_and_peras_state_are_checked() -> None:
    """The positions the ledger-lane strip keeps opaque are typed here: a malformed
    ``AnnTip`` (``enforceSize "AnnTip" 3``) or ``PerasState`` fails as in Haskell.
    """
    data = _read(DISK / "ExtLedgerState_Conway")
    ledger, header, peras = _items(data)
    bad_tip = b"\x82\x81" + b"\x82\x06\x82\x00\x00" + _items(header)[1]
    with pytest.raises(DecoderErrorDeserialiseFailure, match="AnnTip"):
        S.decode_disk_ext_ledger_state(b"\x83" + ledger + bad_tip + peras)
    with pytest.raises(DecoderErrorDeserialiseFailure, match="PerasEpochContextResolver"):
        S.decode_disk_ext_ledger_state(b"\x83" + ledger + header + b"\x82\x82\x05\x00\x80")


# ---------------------------------------------------------------------------
# The devnet snapshot state file (db-analyser, cardano-node 11.2.4)
# ---------------------------------------------------------------------------


def test_devnet_state_file_decodes_to_the_snapshot_tip_and_round_trips() -> None:
    data = DEVNET_STATE.read_bytes()
    chain = json.loads((DEVNET / "chain.json").read_bytes())
    st = S.decode_ext_ledger_state(data)
    slot, tip_hash = chain["tip_slot"], bytes.fromhex(chain["tip_hash"])
    assert st.ledger_state.era == CardanoEra.CONWAY
    shelley_tip = st.ledger_state.current.current_state.shelley_ledger_tip
    assert (shelley_tip.shelley_tip_slot_no, shelley_tip.shelley_tip_hash) == (slot, tip_hash)
    assert st.header_state.header_state_tip == AnnTip(
        slot, shelley_tip.shelley_tip_block_no, OneEraTipInfo(CardanoEra.CONWAY, tip_hash)
    )
    praos = st.header_state.header_state_chain_dep.current.current_state
    assert isinstance(praos, PraosState)
    assert praos.praos_state_last_slot == slot
    assert st.header_state.header_state_chain_dep.past == st.ledger_state.past
    assert st.peras_state == DEFAULT_PERAS_STATE
    assert S.encode_ext_ledger_state_file(st) == data
    # The ChainDepState inside is the file's own bytes.
    ext = _items(data)[1]
    assert (
        sd.encode_disk_chain_dep_state(st.header_state.header_state_chain_dep)
        == _items(_items(ext)[1])[1]
    )
    assert encode_praos_state(praos) in data


def test_devnet_state_file_agrees_with_the_ledger_lane_reader() -> None:
    """``consensus.shelley.snapshot_codec`` (plan module 4.19) reads the same file with
    its own ExtLedgerState strip; the ledger and ChainDepState values agree, and its
    opaque ``AnnTip`` bytes are this module's typed tip.
    """
    from vibe.cardano.consensus.shelley import snapshot_codec as sc

    data = DEVNET_STATE.read_bytes()
    ours, theirs = S.decode_ext_ledger_state(data), sc.decode_snapshot_state(data)
    assert ours.ledger_state == theirs.ledger_state
    assert ours.header_state.header_state_chain_dep == theirs.header_state.header_state_chain_dep
    assert b"\x81" + sd.encode_disk_ann_tip(ours.header_state.header_state_tip) == (
        theirs.header_state.header_state_tip
    )


def test_unknown_snapshot_encoding_version_is_an_explicit_error() -> None:
    """A versioned file of version 2 (a later snapshot encoding) is
    ``UnknownVersion 2`` (Versioned.hs:156-162), read before the ledger state.
    """
    data = DEVNET_STATE.read_bytes()
    assert data[:2] == b"\x82\x01"
    for version in (0, 2, 3):
        with pytest.raises(S.UnknownSnapshotEncodingVersion) as ei:
            S.decode_ext_ledger_state(b"\x82" + bytes([version]) + data[2:])
        assert ei.value.version == version
        assert f"UnknownVersion {version}" in ei.value.message


def test_pre_versioned_state_file_reads() -> None:
    """``decodeOldFormat (Just 3)``: ``[WithOrigin tip, chainLength, ext]``, tip and length
    dropped (Snapshots.hs:497-507).
    """
    data = DEVNET_STATE.read_bytes()
    ext = data[2:]
    tip = b"\x81\x82" + b"\x19\x05\x45" + b"\x58\x20" + bytes(32)  # [[1349, hash]]
    old = b"\x83" + tip + b"\x18\x42" + ext
    assert S.decode_ext_ledger_state(old) == S.decode_ext_ledger_state(data)
    origin = b"\x83\x80\x00" + ext
    assert S.decode_ext_ledger_state(origin) == S.decode_ext_ledger_state(data)


def test_state_file_failures() -> None:
    data = DEVNET_STATE.read_bytes()
    with pytest.raises(S.InvalidSnapshotStart):
        S.decode_ext_ledger_state(b"\x84" + data[1:])
    with pytest.raises(DecoderErrorLeftover):
        S.decode_ext_ledger_state(data + b"\x00")
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        S.decode_ext_ledger_state(data[:-3])
    assert ei.value.label == ""  # readIncremental's ReadFailed


def test_state_file_into_a_state_store(tmp_path: Path) -> None:
    """With a ``StateStore`` the ``NewEpochState`` maps stream into it (decision A3);
    a failure after the ``NewEpochState`` (a bad Peras state) leaves the store as it
    was (one atomic load, ``StateStore.loading``).
    """
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS
    from vibe.cardano.ledger.state_store.store import StateStore

    data = DEVNET_STATE.read_bytes()
    other = (
        ROOT / "tests/conformance/vectors/ledger/devnet-conway-n2c/snapshot/1358_db-analyser/state"
    ).read_bytes()
    with StateStore.open(tmp_path / "store") as store:
        st = S.decode_ext_ledger_state(data, store=store)
        assert store.count_rows(ACCOUNTS, b"") > 0
        assert S.encode_ext_ledger_state_file(st) == data
        before = dict(store.anchor_map(ACCOUNTS).items())
        bad = other[:-1] + b"\x01"  # PerasState [] -> 1: fails after the NewEpochState
        assert other[-1:] == b"\x80"
        with pytest.raises(DecoderErrorDeserialiseFailure):
            S.decode_ext_ledger_state(bad, store=store)
        assert dict(store.anchor_map(ACCOUNTS).items()) == before
        S.decode_ext_ledger_state(other, store=store)
        assert dict(store.anchor_map(ACCOUNTS).items()) != before
