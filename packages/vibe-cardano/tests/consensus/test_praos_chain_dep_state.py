"""PraosState (plan module m7.3.3) against Haskell's own bytes.

Every assertion in the ``golden`` tests compares with bytes a Haskell node or
the Haskell test suite wrote; nothing is checked against a vibe round trip
alone.

* Vendored goldens: the ``PraosState`` inside ``ChainDepState_*`` and
  ``ExtLedgerState_*`` of ouroboros-consensus-cardano
  (golden/cardano/disk) decode and re-encode byte-identically.
* Devnet snapshots: the ``PraosState`` of the two db-analyser 11.2.4
  snapshots in ``tests/conformance/vectors/ledger`` do too.
* Decoder verdicts: 44 mutated encodings that the 11.2.4 ledger oracle
  either rejected (with Haskell's error) or accepted and re-encoded
  (``vibe.tools.oracle.praos_state_vectors``); vibe agrees on every verdict
  and every re-encoding.
* Nonce evolution: preview ``PraosState`` values written by Haskell nodes,
  and the original preview block headers between them
  (``tests/fixtures/praos/preview``). Ticking and reupdating the first state
  with each header gives the second byte for byte, across an epoch boundary,
  and with the Babbage (3k/f) and Conway (4k/f) randomness stabilisation
  windows each shown to matter.

Haskell: ``Ouroboros.Consensus.Protocol.Praos``
(vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs).
"""

from __future__ import annotations

import json
import os
from fractions import Fraction
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX, CardanoEra
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.keys import KeyHash, VKey, hash_key
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.protocol.praos.header import OCert

REPO_ROOT = Path(__file__).resolve().parents[4]
DISK_GOLDENS = (
    REPO_ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
)
DEVNET_SNAPSHOTS = REPO_ROOT / "tests/conformance/vectors/ledger"
ORACLE_VECTORS = Path(__file__).parent / "golden/praos_state_decode.oracle.jsonl"
PREVIEW = Path(__file__).resolve().parents[1] / "fixtures/praos/preview"


def _golden(name: str) -> bytes:
    path = DISK_GOLDENS / name
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell golden {path}: check out submodules")
        pytest.skip(f"Haskell golden {name} not checked out (git submodule update)")
    return path.read_bytes()


# --- structure-only slicing of Haskell's bytes (no vibe decoding) ------------


def _current_era_state(r: CborReader) -> tuple[int, int]:
    """Span of the current era's value in the HFC telescope at ``r``."""
    eras = r.decode_list_len()
    for _ in range(eras - 1):
        r.skip_term()
    assert r.decode_list_len() == 2  # [bound, value]
    r.skip_term()
    start = r.offset()
    r.skip_term()
    return start, r.offset()


def _chain_dep_state_slice(data: bytes) -> bytes:
    """The ``PraosState`` in a ``ChainDepState_*`` golden (an HFC telescope)."""
    r = CborReader(data)
    s, e = _current_era_state(r)
    assert r.at_end()
    return data[s:e]


def _ext_ledger_state_slice(data: bytes) -> bytes:
    """The ``PraosState`` in an ``ExtLedgerState`` encoding: ``[ledger, [tip, telescope], ...]``."""
    r = CborReader(data)
    r.decode_list_len()
    r.skip_term()
    assert r.decode_list_len() == 2
    r.skip_term()
    s, e = _current_era_state(r)
    return data[s:e]


def _snapshot_slice(data: bytes) -> bytes:
    """The ``PraosState`` in a LedgerDB snapshot ``state`` file (``encodeVersion 1``)."""
    assert data[:2] == bytes([0x82, 0x01])
    return _ext_ledger_state_slice(data[2:])


# --- vendored goldens ---------------------------------------------------------


@pytest.mark.golden
@pytest.mark.parametrize("era", ["Babbage", "Conway", "Dijkstra"])
@pytest.mark.parametrize("kind", ["ChainDepState", "ExtLedgerState"])
def test_vendored_golden_round_trips(kind: str, era: str) -> None:
    data = _golden(f"{kind}_{era}")
    cut = _chain_dep_state_slice if kind == "ChainDepState" else _ext_ledger_state_slice
    praos = cut(data)
    state = P.decode_praos_state(praos)
    assert P.encode_praos_state(state) == praos
    # Generators.hs builds the golden state from these values.
    assert state.praos_state_last_slot == 1
    assert sorted(state.praos_state_ocert_counters.values()) == [1, 2]
    assert state.praos_state_epoch_nonce == NEUTRAL_NONCE
    assert state.praos_state_previous_epoch_nonce == NEUTRAL_NONCE


@pytest.mark.golden
@pytest.mark.parametrize(
    "snapshot",
    ["devnet-conway/snapshot/1349_db-analyser", "devnet-conway-n2c/snapshot/1358_db-analyser"],
)
def test_devnet_snapshot_round_trips(snapshot: str) -> None:
    data = (DEVNET_SNAPSHOTS / snapshot / "state").read_bytes()
    praos = _snapshot_slice(data)
    state = P.decode_praos_state(praos)
    assert P.encode_praos_state(state) == praos
    assert state.praos_state_last_slot == int(snapshot.rsplit("/", 1)[1].split("_")[0])


# --- decoder verdicts frozen from the 11.2.4 ledger oracle ---------------------


def _oracle_rows() -> list[dict]:
    return [json.loads(line) for line in ORACLE_VECTORS.read_text().splitlines()]


@pytest.mark.golden
@pytest.mark.parametrize("row", _oracle_rows(), ids=lambda r: r["name"])
def test_decoder_agrees_with_haskell_verdict(row: dict) -> None:
    data = bytes.fromhex(row["cbor"])
    if row["accepted"]:
        state = P.decode_praos_state(data)
        assert P.encode_praos_state(state).hex() == row["haskell_reencoding"]
    else:
        with pytest.raises(DecoderError):
            P.decode_praos_state(data)


def test_oracle_vectors_cover_both_verdicts() -> None:
    rows = _oracle_rows()
    assert len(rows) == 44
    assert sum(r["accepted"] for r in rows) == 14
    assert rows[0]["name"] == "control" and rows[0]["haskell_reencoding"] == rows[0]["cbor"]


# --- nonce evolution over real preview headers ---------------------------------

#: Preview genesis: k = 432, f = 1/20, 86400-slot epochs from slot 0, 1 s slots.
PREVIEW_K = 432
PREVIEW_ASC = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))


def _preview_cfg(era: CardanoEra) -> P.PraosConfig:
    params = P.mk_praos_params(
        era,
        slots_per_kes_period=129600,
        active_slots_coeff=PREVIEW_ASC,
        security_param=PREVIEW_K,
        max_kes_evolutions=62,
        max_major_pv=MaxMajorProtVer(11),
    )
    return P.PraosConfig(params, fixed_epoch_info(86400, SlotLength(Fraction(1))))


def _fixture(name: str) -> bytes:
    path = PREVIEW / name
    if not path.is_file():
        pytest.skip(f"fixture {name} not present")
    return path.read_bytes()


def _headers(name: str) -> list[tuple[int, P.HeaderView]]:
    """``(slot, HeaderView)`` for each original header in a CBOR-sequence fixture."""
    data = _fixture(name)
    r = CborReader(data)
    out = []
    while not r.at_end():
        start = r.offset()
        r.skip_term()
        body, sig = cbor2.loads(data[start : r.offset()])
        _bno, slot, prev, vk, vrf_vk, (out_, proof), _size, _hash, ocert, _pv = body
        view = P.HeaderView(
            hv_prev_hash=prev,
            hv_vk=VKey(vk),
            hv_vrf_vk=vrf_vk,
            hv_vrf_res=CertifiedVRF(out_, proof),
            hv_ocert=OCert(*ocert),
            hv_slot_no=slot,
            hv_signed=None,  # type: ignore[arg-type]  # not read by the state update
            hv_signature=sig,
        )
        out.append((slot, view))
    return out


# cardano-node 10.x wrote a 7-field PraosState (no praosStatePreviousEpochNonce;
# ouroboros-consensus commit 5598d9fbbb, "Store previous epoch nonce in
# PraosState", changed `enforceSize "PraosState" 7` to 8 with the version kept
# at 0). The two 10.x preview states are read by inserting the field (its value
# is never read before the first epoch boundary overwrites it) and compared
# with it removed again: the other seven fields are compared byte for byte.
def _legacy7_to_8(data: bytes) -> bytes:
    r = CborReader(data)
    assert data[:3] == bytes([0x82, 0x00, 0x87])
    r.decode_list_len(), r.decode_word(), r.decode_list_len()
    for _ in range(5):  # slot, counters, evolving, candidate, epoch
        r.skip_term()
    at = r.offset()
    return bytes([0x82, 0x00, 0x88]) + data[3:at] + NEUTRAL_NONCE.to_cbor() + data[at:]


def _drop_previous_epoch_nonce(data: bytes) -> bytes:
    r = CborReader(data)
    assert data[:3] == bytes([0x82, 0x00, 0x88])
    r.decode_list_len(), r.decode_word(), r.decode_list_len()
    for _ in range(5):
        r.skip_term()
    at = r.offset()
    r.skip_term()
    return bytes([0x82, 0x00, 0x87]) + data[3:at] + data[r.offset() :]


def _start(name: str) -> P.PraosState:
    data = _fixture(name)
    if data[2] == 0x87:
        state = P.decode_praos_state(_legacy7_to_8(data))
        assert _drop_previous_epoch_nonce(P.encode_praos_state(state)) == data
        return state
    state = P.decode_praos_state(data)
    assert P.encode_praos_state(state) == data
    return state


def _expected(name: str, got: P.PraosState) -> tuple[bytes, bytes]:
    data = _fixture(name)
    enc = P.encode_praos_state(got)
    return (_drop_previous_epoch_nonce(enc) if data[2] == 0x87 else enc), data


def _replay(cfg: P.PraosConfig, state: P.PraosState, headers, lo: int, hi: int) -> P.PraosState:
    n = 0
    for slot, view in headers:
        if lo < slot <= hi:
            ticked = P.tick_chain_dep_state(cfg, None, slot, state)
            state = P.reupdate_chain_dep_state(cfg, view, slot, ticked)
            n += 1
    assert n > 0
    return state


#: (id, era, start state, end state, headers, start slot, end slot)
PREVIEW_VECTORS = [
    # Inside epoch 1038 after both window cut-offs: the candidate is frozen.
    (
        "conway_frozen_candidate",
        CardanoEra.CONWAY,
        "praos_state_89765262.cbor",
        "praos_state_89766608.cbor",
        "headers_89765263_89771093.cbor",
        89765262,
        89766608,
    ),
    # Across the epoch 1038/1039 boundary (slot 89769600): the tick moves the
    # epoch, previous-epoch and last-epoch-block nonces.
    (
        "conway_epoch_boundary",
        CardanoEra.CONWAY,
        "praos_state_89766608.cbor",
        "praos_state_89771093.cbor",
        "headers_89765263_89771093.cbor",
        89766608,
        89771093,
    ),
    # Babbage epoch 200 (first slot 17280000): from before the 4k/f cut-off
    # (17331840) to after the 3k/f cut-off (17340480).
    (
        "babbage_window_3k_f",
        CardanoEra.BABBAGE,
        "praos_state_17331828.cbor",
        "praos_state_17340524.cbor",
        "headers_17331829_17340524.cbor",
        17331828,
        17340524,
    ),
    # Conway epoch 1038 (first slot 89683200): the same two cut-offs
    # (89735040 and 89743680).
    (
        "conway_window_4k_f",
        CardanoEra.CONWAY,
        "praos_state_89735034.cbor",
        "praos_state_89743744.cbor",
        "headers_89735035_89743744.cbor",
        89735034,
        89743744,
    ),
]


@pytest.mark.golden
@pytest.mark.parametrize(
    ("era", "start", "end", "headers", "lo", "hi"),
    [v[1:] for v in PREVIEW_VECTORS],
    ids=[v[0] for v in PREVIEW_VECTORS],
)
def test_preview_nonce_evolution_matches_haskell(
    era: CardanoEra, start: str, end: str, headers: str, lo: int, hi: int
) -> None:
    got = _replay(_preview_cfg(era), _start(start), _headers(headers), lo, hi)
    ours, haskell = _expected(end, got)
    assert ours == haskell


@pytest.mark.golden
@pytest.mark.parametrize(
    ("era", "other", "start", "end", "headers", "lo", "hi"),
    [
        (CardanoEra.BABBAGE, CardanoEra.CONWAY, *PREVIEW_VECTORS[2][2:]),
        (CardanoEra.CONWAY, CardanoEra.BABBAGE, *PREVIEW_VECTORS[3][2:]),
    ],
    ids=["babbage_with_4k_f_window", "conway_with_3k_f_window"],
)
def test_window_vectors_distinguish_the_windows(
    era: CardanoEra, other: CardanoEra, start: str, end: str, headers: str, lo: int, hi: int
) -> None:
    """The other era's window gives a different candidate nonce, so each vector pins its window."""
    got = _replay(_preview_cfg(other), _start(start), _headers(headers), lo, hi)
    ours, haskell = _expected(end, got)
    assert ours != haskell
    want = P.decode_praos_state(haskell)
    assert got.praos_state_candidate_nonce != want.praos_state_candidate_nonce
    assert got.praos_state_evolving_nonce == want.praos_state_evolving_nonce


@pytest.mark.golden
def test_epoch_boundary_vector_crosses_a_boundary() -> None:
    start = _start("praos_state_89766608.cbor")
    end = P.decode_praos_state(_fixture("praos_state_89771093.cbor"))
    assert end.praos_state_previous_epoch_nonce == start.praos_state_epoch_nonce
    assert end.praos_state_epoch_nonce != start.praos_state_epoch_nonce


# --- the per-era window (Cardano/Node.hs) --------------------------------------


@pytest.mark.parametrize(
    ("era", "window"),
    [
        (CardanoEra.BABBAGE, 25920),  # ceiling (3 * 432 / (1/20))
        (CardanoEra.CONWAY, 34560),  # ceiling (4 * 432 / (1/20))
        (DIJKSTRA_ERA_INDEX, 34560),
    ],
)
def test_preview_randomness_stabilisation_window(era: CardanoEra, window: int) -> None:
    cfg = _preview_cfg(era)
    assert cfg.praos_params.praos_randomness_stabilisation_window == window
    assert P.protocol_security_param(cfg).max_rollbacks == PREVIEW_K
    assert P.proto_max_major_pv(cfg) == MaxMajorProtVer(11)


@pytest.mark.parametrize(
    "era",
    [CardanoEra.BYRON, CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY, CardanoEra.ALONZO],
)
def test_no_praos_params_for_tpraos_eras(era: CardanoEra) -> None:
    with pytest.raises(ValueError):
        _preview_cfg(era)


# --- small behaviours of the Haskell functions ----------------------------------


def _state(**kw) -> P.PraosState:
    base = dict(
        praos_state_last_slot=ORIGIN,
        praos_state_ocert_counters={},
        praos_state_evolving_nonce=Nonce(b"\x01" * 32),
        praos_state_candidate_nonce=Nonce(b"\x02" * 32),
        praos_state_epoch_nonce=Nonce(b"\x03" * 32),
        praos_state_previous_epoch_nonce=NEUTRAL_NONCE,
        praos_state_lab_nonce=Nonce(b"\x05" * 32),
        praos_state_last_epoch_block_nonce=Nonce(b"\x06" * 32),
    )
    base.update(kw)
    return P.PraosState(**base)


def test_is_new_epoch_counts_origin_as_epoch_zero() -> None:
    ei = fixed_epoch_info(100, SlotLength(Fraction(1)))
    assert not P.is_new_epoch(ei, ORIGIN, 0)
    assert not P.is_new_epoch(ei, ORIGIN, 99)
    assert P.is_new_epoch(ei, ORIGIN, 100)
    assert not P.is_new_epoch(ei, 150, 199)
    assert P.is_new_epoch(ei, 150, 200)


def test_tick_within_an_epoch_keeps_the_state() -> None:
    cfg = _preview_cfg(CardanoEra.CONWAY)
    st = _state(praos_state_last_slot=10)
    ticked = P.tick_chain_dep_state(cfg, "view", 20, st)
    assert ticked.ticked_praos_state_chain_dep_state == st
    assert ticked.ticked_praos_state_ledger_view == "view"


def test_tick_at_an_epoch_boundary_moves_the_epoch_nonces() -> None:
    cfg = _preview_cfg(CardanoEra.CONWAY)
    st = _state(praos_state_last_slot=86399)
    got = P.tick_chain_dep_state(cfg, None, 86400, st).ticked_praos_state_chain_dep_state
    from vibe.cardano.ledger.core.base_types import nonce_combine

    assert got.praos_state_epoch_nonce == nonce_combine(
        st.praos_state_candidate_nonce, st.praos_state_last_epoch_block_nonce
    )
    assert got.praos_state_previous_epoch_nonce == st.praos_state_epoch_nonce
    assert got.praos_state_last_epoch_block_nonce == st.praos_state_lab_nonce
    assert got.praos_state_evolving_nonce == st.praos_state_evolving_nonce


def test_nonces_and_counters_views() -> None:
    kh = KeyHash(b"\x07" * 28)
    st = _state(praos_state_ocert_counters={kh: 3})
    nonces = P.get_praos_nonces(st)
    assert nonces.previous_lab_nonce == st.praos_state_last_epoch_block_nonce
    assert nonces.lab_nonce == st.praos_state_lab_nonce
    assert nonces.candidate_nonce == st.praos_state_candidate_nonce
    assert P.get_op_cert_counters(st) == {kh: 3}


@pytest.mark.golden
def test_hash_key_matches_haskell_counter_keys() -> None:
    """Each preview issuer's ``hashKey`` is a key of Haskell's counters, with its opcert number."""
    end = P.decode_praos_state(_fixture("praos_state_89771093.cbor"))
    headers = [v for s, v in _headers("headers_89765263_89771093.cbor") if s > 89766608]
    latest = {}
    for view in headers:
        latest[hash_key(view.hv_vk)] = view.hv_ocert.n
    assert latest
    for kh, n in latest.items():
        assert end.praos_state_ocert_counters[kh] == n


def test_encoder_rejects_what_haskell_cannot_represent() -> None:
    with pytest.raises(ValueError):
        P.encode_praos_state(_state(praos_state_ocert_counters={KeyHash(b"\x00" * 27): 0}))
    with pytest.raises(ValueError):
        P.encode_praos_state(_state(praos_state_last_slot=2**64))


def test_decode_rejects_trailing_bytes() -> None:
    data = P.encode_praos_state(_state())
    with pytest.raises(DecoderError):
        P.decode_praos_state(data + b"\x00")


# --- devnet acceptance (needs the devnet host) ----------------------------------

_DEVNET_LOCKED = "devnet host locked until 2026-12-24T03:33Z (m7 devnet-run lock)"


@pytest.mark.devnet
@pytest.mark.skip(reason=_DEVNET_LOCKED)
def test_devnet_protocol_state_matches_haskell_after_epochs() -> None:
    """``cardano-cli query protocol-state`` of a Haskell devnet node equals our PraosState.

    Run a devnet of two Haskell nodes for three or more epoch boundaries,
    take ``query protocol-state --output-cbor`` at a tip, replay the same
    headers through ``tick_chain_dep_state`` / ``reupdate_chain_dep_state``
    from the devnet's initial ``PraosState``, and compare the bytes.
    """
    raise AssertionError("not reached")
