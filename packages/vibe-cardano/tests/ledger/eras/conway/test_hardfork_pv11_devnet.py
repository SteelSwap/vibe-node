"""NEWEPOCH, EPOCH and HARDFORK at a real PV 10 to 11 boundary of the 11.2.4 devnet (M7.4.23).

Module M7.0.12's scenario (infra/devnet/scripts/hardfork_pv11.sh): two Haskell 11.2.4
nodes elect a committee, propose a ``HardForkInitiation`` to 11.0 and vote Yes with
their DReps, pools and committee; the pulser started at the next boundary ratifies it
(the ``ratify`` boundary) and EPOCH enacts it at the one after (the ``enact``
boundary: Conway Rules/Epoch.hs:300-319, then HARDFORK, Epoch.hs:371-375,
HardFork.hs:66-118, cardano-ledger 8af7a3a9). The pinned 11.2.4 ledger oracle ticked
each boundary's ``before`` snapshot (db-analyser's, the epoch's last block) to the
boundary's first slot (vibe.tools.oracle.hardfork_pv11_vectors, frozen in
tests/conformance/vectors/ledger/hardfork-pv11/).

vibe's whole TICK (``applyTick``: NEWEPOCH with the pulsing reward update completed,
EPOCH with the DRep pulser's ratify state enacted, HARDFORK) on the decoded pre-state
must give Haskell's post-state, part by part and then byte for byte. The block-by-block
replay of the whole scenario is tests/conformance/differential/block/test_preview_replay.py,
"The PV 10 to 11 hard fork".
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
from typing import Any

import pytest

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import Globals, mk_shelley_globals
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.ledger.small_steps import EventPolicy

from ..shelley._boundary import ROOT, hfc_epoch_info
from .test_hard_fork import _pparams, _typed_with_versions
from .test_tick_vectors import _compare

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

CONWAY = nes_codec.CONWAY
VECTORS = ROOT / "tests/conformance/vectors/ledger/hardfork-pv11"
ENV = VECTORS / "chain/env"
META = json.loads((VECTORS / "meta.json").read_text())
CASES = {c["name"]: c for c in META["cases"]}


@functools.cache
def _globals(tip: int) -> Globals:
    """``mkShelleyGlobals`` of the scenario's genesis, with the HFC ``EpochInfo`` its
    ledger sees at ``tip`` (every era from epoch 0, 2000-slot epochs).
    """
    g = mk_shelley_globals(
        shelley_genesis_from_json(a.loads((ENV / "shelley-genesis.json").read_bytes())), None
    )
    return dataclasses.replace(g, epoch_info=hfc_epoch_info(ENV, tip, (0, 0, 0, 0, 0, 0)))


def _files(name: str) -> dict[str, bytes]:
    c = CASES[name]
    out = {f: (VECTORS / name / f).read_bytes() for f in c["sha256"]}
    for f, data in out.items():
        assert hashlib.sha256(data).hexdigest() == c["sha256"][f], f
    return out


def _version(nes: Any) -> tuple[int, int]:
    """The current protocol version of a decoded state (its gov state's bytes) or of
    vibe's ticked one (a typed ``ConwayGovState``).
    """
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    cur = gov.cgs_cur_pparams if hasattr(gov, "cgs_cur_pparams") else _pparams(gov.raw)[0]
    pv = cur.cpp_protocol_version
    return int(pv.major), int(pv.minor)


def _decode(data: bytes) -> Any:
    return nes_codec.decode_new_epoch_state(data, CONWAY)


def test_the_vectors_are_the_scenarios() -> None:
    """What Haskell did, read from its own states: PV 10.0 until the enacting boundary,
    11.0 after it, the previous parameters 10.0; the boundaries the run recorded.
    """
    assert set(CASES) == {"ratify-before", "enact-before"}
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    facts = json.loads((VECTORS / "run/facts.json").read_text())
    el = json.loads((ENV / "shelley-genesis.json").read_text())["epochLength"]
    for name, boundary in (("ratify-before", "ratify"), ("enact-before", "enact")):
        assert CASES[name]["tick_slot"] == facts[f"{boundary}_boundary_epoch"] * el
    files = _files("ratify-before")
    assert _version(_decode(files["pre.nes.cbor"])) == _version(_decode(files["post.nes.cbor"]))
    assert _version(_decode(files["post.nes.cbor"])) == (10, 0)
    files = _files("enact-before")
    pre, post = _decode(files["pre.nes.cbor"]), _decode(files["post.nes.cbor"])
    assert (_version(pre), _version(post)) == ((10, 0), (11, 0))
    _cur, prev, _future = _pparams(post.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw)
    assert int(prev.cpp_protocol_version.major) == 10
    assert post.nes_el == pre.nes_el + 1


@pytest.mark.parametrize("name", ["ratify-before", "enact-before"])
def test_tick_across_the_boundary_matches_haskell(name: str) -> None:
    """``applyTick`` of the epoch's last state to the boundary's first slot: NEWEPOCH
    (the reward pulser completed and applied), EPOCH (the ratify state the DRep pulser
    computed over the ``HardForkInitiation`` and its votes enacted at ``enact``, a fresh
    pulser started at ``ratify``) and, at ``enact``, HARDFORK to 11.0: Haskell's whole
    post ``NewEpochState``.
    """
    c = CASES[name]
    files = _files(name)
    pre = _decode(files["pre.nes.cbor"])
    post = _decode(files["post.nes.cbor"])
    got, _events = apply_tick(
        EventPolicy.EVENT_POLICY_RETURN,
        _globals(c["tip_slot"]),
        _typed_with_versions(pre),
        c["tick_slot"],
    )
    assert _version(got) == _version(post)
    _compare(got, post, files["post.pd.cbor"], files["post.nes.cbor"])
