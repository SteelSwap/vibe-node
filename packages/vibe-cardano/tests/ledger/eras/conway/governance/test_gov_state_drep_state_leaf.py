"""The governance codecs' ``DRepState`` leaf (M7.4.23a, EPOCH-01) against Haskell's bytes.

``_wire.enc_drep_state`` / ``dec_drep_state`` are the leaf the gov-state codecs reach
the pulser snapshot's ``psDRepState`` values through (DRepPulser.hs:147-172). They
delegate to the one port of ``EncCBOR``/``DecCBOR DRepState``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:178-199),
``eras/conway/state/vstate.py``, which the voting state already uses.

The proof is the 18 ``NewEpochState`` files of the frozen 11.2.4 epoch-boundary
vectors (tests/conformance/vectors/ledger/epoch-boundary/, 9 boundaries, pre and
post): each gov state decodes fully typed and re-encodes to Haskell's bytes, and so
does the whole state around it.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor
from vibe.cardano.ledger.eras.conway.governance.state import (
    decode_conway_gov_state,
    encode_conway_gov_state,
)
from vibe.cardano.ledger.eras.conway.state import vstate
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[7]
VECTORS = ROOT / "tests/conformance/vectors/ledger/epoch-boundary"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
FILES = [
    (c["name"], f, c["sha256"][f])
    for c in META.get("cases", [])
    for f in ("pre.nes.cbor", "post.nes.cbor")
]
CONWAY_VERSION = Version(9)


def _nes_file(name: str, f: str, sha: str) -> bytes:
    data = (VECTORS / name / f).read_bytes()
    assert hashlib.sha256(data).hexdigest() == sha
    return data


def _typed_gov(nes: Any) -> Any:
    raw = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw
    return raw, decode_full(CONWAY_VERSION, "ConwayGovState", decode_conway_gov_state, raw)


def test_the_vectors_are_present() -> None:
    if not FILES:
        pytest.skip("epoch-boundary vectors not recorded")
    assert len(FILES) == 18


@pytest.mark.parametrize(("name", "f", "sha"), FILES, ids=[f"{n}/{f}" for n, f, _ in FILES])
def test_the_gov_state_and_the_whole_state_round_trip(name: str, f: str, sha: str) -> None:
    """Typed, with no stand-in leaf: the gov state's bytes and the file's bytes back."""
    data = _nes_file(name, f, sha)
    nes = nes_codec.decode_new_epoch_state(data, nes_codec.CONWAY)
    raw, gov = _typed_gov(nes)
    assert encode_conway_gov_state(gov) == raw
    pulser = gov.cgs_drep_pulsing_state
    assert isinstance(pulser, DRComplete)
    drep_state = pulser.snapshot.ps_drep_state
    assert all(isinstance(v, DRepState) for v in drep_state.values())
    us = dataclasses.replace(nes.nes_es.es_l_state.ls_utxo_state, utxos_gov_state=gov)
    ls = dataclasses.replace(nes.nes_es.es_l_state, ls_utxo_state=us)
    typed = dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_l_state=ls))
    assert nes_codec.encode_new_epoch_state(typed, nes_codec.CONWAY) == data


def test_the_vectors_exercise_the_leaf() -> None:
    """Not vacuous: the pulser snapshots carry DReps, some with delegators."""
    if not FILES:
        pytest.skip("epoch-boundary vectors not recorded")
    states = [
        v
        for name, f, sha in FILES
        for v in _typed_gov(
            nes_codec.decode_new_epoch_state(_nes_file(name, f, sha), nes_codec.CONWAY)
        )[1].cgs_drep_pulsing_state.snapshot.ps_drep_state.values()
    ]
    assert states
    assert any(s.drep_delegs for s in states)


def _leaf_round_trip(s: DRepState) -> bytes:
    data = _wire.enc_drep_state(s)
    e = Encoder(Version(9))
    vstate.enc_drep_state(e, s)
    assert data == e.result()
    assert decode_full(CONWAY_VERSION, "DRepState", _wire.dec_drep_state, data) == s
    return data


def test_the_leaf_is_the_voting_states_port() -> None:
    """``Rec DRepState`` of 4: ``[expiry, [anchor]?, deposit, 258([cred])]`` (DRep.hs:192-199)."""
    anchor = Anchor("https://example.org/drep.json", bytes(range(32)))
    delegs = frozenset({key_hash_obj(bytes([2]) * 28), script_hash_obj(bytes([1]) * 28)})
    full = _leaf_round_trip(DRepState(7, anchor, CompactCoin(500_000_000), delegs))
    assert full[:2] == b"\x84\x07"
    empty = _leaf_round_trip(DRepState(0, None, CompactCoin(0), frozenset()))
    assert empty == bytes.fromhex("84008000d9010280")
    # more than 23 delegators: from version 9 ``encodeSet`` is tag 258 and an
    # indefinite-length list (variableListLenEncoding, Encoder.hs:458-468)
    many = frozenset(key_hash_obj(bytes([n]) * 28) for n in range(30))
    big = _leaf_round_trip(DRepState(1, None, CompactCoin(1), many))
    assert big[:4] == bytes.fromhex("84018001") and big[4:7] == b"\xd9\x01\x02"
    assert big[7] == 0x9F and big[-1] == 0xFF
