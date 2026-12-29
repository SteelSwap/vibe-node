"""M7.4.15 against Haskell on preview: ``startStep`` and 560 pulses with ``a0 > 0`` and real pledges.

The devnet vectors (``test_rupd_vectors.py``) check the pulser block by block, but the
devnet has ``a0 = 0`` and pools with pledge 0. Preview snapshot A (db-analyser 11.2.4,
slot 89,735,034, epoch 1038; ``VIBE_PREVIEW_SNAPSHOT_A``, a V2 snapshot directory whose
``state`` file's SHA-256 is checked against the committed preview-replay meta; nothing
of it is in the repository) holds Haskell's ``Pulsing`` ``nesRu``, part way through:
RUPD started 4k/f = 34,560 slots into the epoch (Rupd.hs:107-152) and has pulsed since.

``startStep`` reads the go snapshot, ``nesBprev``, the reserves, the fee pot ``ssFee``,
``NonMyopic`` and the previous parameters (PulsingReward.hs:94-212), none of which
change inside an epoch, so vibe's ``start_step`` on A's own state must give Haskell's
start. One input did move since the start: the accounts, whose key set becomes
``fvAddrsRew`` (:201); 26 accounts were registered since, so vibe's set holds
Haskell's and those. This test checks:

* the ``RewardSnapShot`` (``rewFees``, ``rewProtocolVersion``, ``rewNonMyopic``,
  ``deltaR1``, ``rewR`` with ``a0 = 0.3``, ``deltaT1``, ``rewLeaders`` and, where the C
  library is glibc, ``rewLikelihoods``: see ``test_reward_info_preview.py``) byte for byte;
* ``FreeVars`` (``fvTotalStake``, ``fvProtVer``, every ``fvPoolRewardInfo``) and the pulse
  size byte for byte, and Haskell's ``fvAddrsRew`` inside vibe's;
* then, with Haskell's ``fvAddrsRew`` (and likelihoods), ``pulseStep`` until as many
  delegators are left as in A (560 pulses of 6, 3,360 member rewards): the whole
  ``Pulsing`` update, balance and accumulated answer included, equals A's byte for byte.

Haskell: cardano-ledger 8af7a3a9, Shelley/LedgerState/PulsingReward.hs:94-225,
Shelley/RewardUpdate.hs:250-311 (``rewardStakePoolMember``, the ``Pulsable`` instance).
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import platform
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import mk_shelley_globals
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.ledger.eras.shelley.pulsing_reward import pulse_step, start_step
from vibe.cardano.ledger.eras.shelley.reward_update import (
    Pulsing,
    enc_free_vars,
    enc_pulsing_rew_update,
    enc_reward_snap_shot,
)

REPO = Path(__file__).resolve().parents[6]
CONFIG = REPO / "infra/preview-deploy/haskell-preview/config"
REPLAY_META = REPO / "tests/conformance/vectors/block/preview-replay/replay.meta.json"
GLIBC = platform.libc_ver()[0] == "glibc"
SLOTS_PER_EPOCH = 86_400  # preview shelley-genesis epochLength

pytestmark = [
    pytest.mark.oracle,  # preview snapshot A is outside the repository (m7.0.15)
    pytest.mark.conformance,
    pytest.mark.skipif(
        not os.environ.get("VIBE_PREVIEW_SNAPSHOT_A"), reason="VIBE_PREVIEW_SNAPSHOT_A is not set"
    ),
]


@functools.cache
def _nes_a() -> Any:
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state

    raw = (Path(os.environ["VIBE_PREVIEW_SNAPSHOT_A"]) / "state").read_bytes()
    want = json.loads(REPLAY_META.read_text())["files"]["start_snapshot"]["state"]
    assert hashlib.sha256(raw).hexdigest() == want, "not preview snapshot A"
    hfs = decode_ext_ledger_state(raw).ledger_state
    return with_typed_gov_state(hfs.era, hfs.current.current_state).shelley_ledger_state


@functools.cache
def _start() -> Pulsing:
    nes = _nes_a()
    g = mk_shelley_globals(
        shelley_genesis_from_json(a.loads((CONFIG / "shelley-genesis.json").read_bytes())), None
    )
    return start_step(
        SLOTS_PER_EPOCH,
        nes.nes_bprev,
        nes.nes_es,
        Coin(g.max_lovelace_supply),
        g.active_slot_coeff,
        g.security_parameter,
    )


def _bytes(f: Any, x: Any) -> bytes:
    e = Encoder(Version(9))
    f(e, x)
    return e.result()


def _with_haskells_moved_inputs(ours: Pulsing, hs: Pulsing) -> Pulsing:
    """``ours`` with Haskell's ``fvAddrsRew`` (accounts registered since the start are not
    in it) and, off glibc, Haskell's likelihoods (the C library's last bit).
    """
    snap = ours.snapshot
    if not GLIBC:
        snap = dataclasses.replace(snap, rew_likelihoods=hs.snapshot.rew_likelihoods)
    free = dataclasses.replace(
        ours.pulser.free_vars, fv_addrs_rew=hs.pulser.free_vars.fv_addrs_rew
    )
    return Pulsing(snap, dataclasses.replace(ours.pulser, free_vars=free))


def test_a_is_part_way_through_haskells_pulsing() -> None:
    nes = _nes_a()
    hs = nes.nes_ru
    assert nes.nes_el == 1038
    assert isinstance(hs, Pulsing)
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot.ss_active_stake.un_active_stake
    assert 0 < len(hs.pulser.balance) < len(go)
    assert hs.pulser.ans.accum_reward_ans


def test_start_steps_reward_snapshot_equals_haskells() -> None:
    hs = _nes_a().nes_ru
    ours = _start()
    for f in dataclasses.fields(ours.snapshot):
        if f.name != "rew_likelihoods":
            assert getattr(ours.snapshot, f.name) == getattr(hs.snapshot, f.name), f.name
    assert ours.snapshot.rew_r.un_coin > 0 and ours.snapshot.rew_delta_r1.un_coin > 0
    snap = _with_haskells_moved_inputs(ours, hs).snapshot
    assert _bytes(enc_reward_snap_shot, snap) == _bytes(enc_reward_snap_shot, hs.snapshot)


@pytest.mark.skipif(not GLIBC, reason="likelihoods: the C library's log and pow, see ledger gaps")
def test_start_steps_likelihoods_equal_haskells_on_glibc() -> None:
    assert _start().snapshot.rew_likelihoods == _nes_a().nes_ru.snapshot.rew_likelihoods


def test_start_steps_free_vars_equal_haskells() -> None:
    hs = _nes_a().nes_ru
    ours = _start()
    assert ours.pulser.pulse_size == hs.pulser.pulse_size == 6
    of, hf = ours.pulser.free_vars, hs.pulser.free_vars
    assert of.fv_total_stake == hf.fv_total_stake
    assert of.fv_prot_ver == hf.fv_prot_ver
    assert len(of.fv_pool_reward_info) == 120
    assert of.fv_pool_reward_info == hf.fv_pool_reward_info
    assert set(hf.fv_addrs_rew) <= set(of.fv_addrs_rew)
    assert len(set(of.fv_addrs_rew) - set(hf.fv_addrs_rew)) == 26  # registered since the start
    free = _with_haskells_moved_inputs(ours, hs).pulser.free_vars
    assert _bytes(enc_free_vars, free) == _bytes(enc_free_vars, hf)


def test_pulsing_from_the_start_reaches_haskells_update_in_a() -> None:
    hs = _nes_a().nes_ru
    ru: Any = _with_haskells_moved_inputs(_start(), hs)
    left = len(hs.pulser.balance)
    pulses = 0
    while len(ru.pulser.balance) > left:
        ru, _event = pulse_step(ru)
        pulses += 1
    assert pulses == 560
    assert len(ru.pulser.balance) == left
    assert ru == hs
    assert _bytes(enc_pulsing_rew_update, ru) == _bytes(enc_pulsing_rew_update, hs)
