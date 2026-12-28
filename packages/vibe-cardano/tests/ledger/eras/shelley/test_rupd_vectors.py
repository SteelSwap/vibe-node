"""M7.4.15b against Haskell: the reward pulser block by block on a real 11.2.4 chain.

The vectors (``vibe.tools.oracle.rupd_vectors``, pinned e5 oracle image) are Haskell's
``NewEpochState`` after every block of the db-synthesizer devnet chain from slot 1293
(epoch 2) to 1812 (epoch 3), and after a few ticks without a block. Here vibe runs its
own TICK (``apply_tick``: NEWEPOCH, then RUPD with the pulser) on each Haskell state
before a block, with vibe's *own* ``nesRu`` from the step before carried forward, so a
wrong pulse would be compared again at every later block:

* the ``nesRu`` CBOR after every block equals Haskell's: none (too early), the
  ``Pulsing`` of ``startStep`` at 1417, three ``pulseStep`` s, the ``Complete`` that
  Haskell's own pulser produced at 1462 (also decoded and re-encoded byte for byte),
  kept until the boundary, none again from 1519;
* at the boundary, the reward balances, pots and the rest of the state equal Haskell's
  after the boundary block;
* each tick without a block (start, pulse, completion; the boundary from a ``Pulsing``
  update never pulsed, partly pulsed, and from the ``Complete`` one) equals Haskell's
  whole ``NewEpochState``, byte for byte;
* the same pulses with the state loaded into the state store (the balance a ``rupd``
  group, ``fvAddrsRew`` frozen), and ``startStep`` on a store-loaded state whose go
  snapshot and accounts are store tables.

A block body never touches ``nesRu`` (BBODY, LEDGERS), so after a block ``nesRu`` is
TICK's. Haskell: Shelley Rules/Rupd.hs:107-152, LedgerState/PulsingReward.hs:89-280,
RewardUpdate.hs:250-311, Conway Rules/NewEpoch.hs:167-188 (cardano-ledger 8af7a3a9).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events
from vibe.cardano.ledger.eras.shelley.pulsing_reward import pulse_step, start_step
from vibe.cardano.ledger.eras.shelley.reward_update import (
    Complete,
    Pulsing,
    enc_pulsing_rew_update,
)

from ..conway.test_hard_fork import _typed_with_versions
from ._boundary import ROOT, devnet_globals

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

CONWAY = nes_codec.CONWAY
VECTORS = ROOT / "tests/conformance/vectors/ledger/rupd"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
pytestmark.append(pytest.mark.skipif(not META, reason="reward pulser vectors not recorded"))


def _raw(name: str) -> bytes:
    data = (VECTORS / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == META["sha256"][name], name
    return data


def _nes(name: str) -> Any:
    raw = _raw(name)
    nes = nes_codec.decode_new_epoch_state(raw, CONWAY)
    assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw
    return nes


def _ru_bytes(ru: Any) -> bytes | None:
    if ru is None:
        return None
    e = Encoder(CONWAY.version)
    enc_pulsing_rew_update(e, ru)
    return e.result()


def _states() -> list[tuple[int, str]]:
    """``(slot, file)`` of the start state and of the state after each block."""
    return [(META["start"]["slot"], "pre.nes.cbor")] + [
        (s, f"block-{s}.nes.cbor") for s in META["blocks"]
    ]


def _accounts(nes: Any) -> dict[Any, Any]:
    m = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    return {c: m[c].balance for c in m}


def test_the_vectors_reach_every_rupd_branch() -> None:
    """What Haskell did, read from its own states (the vector is not vacuous)."""
    kinds = {s: type(_nes(f).nes_ru).__name__ for s, f in _states()}
    assert kinds[1399] == "NoneType" and kinds[1417] == "Pulsing"
    assert [kinds[s] for s in (1419, 1432, 1451)] == ["Pulsing"] * 3
    assert [kinds[s] for s in (1462, 1463, 1496)] == ["Complete"] * 3
    assert kinds[1519] == "NoneType"
    sizes = [
        len(_nes(f"block-{s}.nes.cbor").nes_ru.pulser.balance) for s in (1417, 1419, 1432, 1451)
    ]
    assert sizes == [3, 2, 1, 0]
    assert META["control"]["ext_ledger_state_equal"] and META["control"]["tip_equal"]
    assert META["oracle"]["target"] == "cardano-node 11.2.4"


def test_nes_ru_after_every_block_equals_haskells() -> None:
    """Run vibe's TICK on Haskell's state before each block, carrying vibe's own ``nesRu``."""
    states = _states()
    ours: Any = _nes(states[0][1]).nes_ru
    compared = 0
    for (prev_slot, prev_file), (slot, file) in zip(states, states[1:], strict=False):
        prev = _typed_with_versions(dataclasses.replace(_nes(prev_file), nes_ru=ours))
        ticked = apply_tick_no_events(devnet_globals(prev_slot), prev, slot)
        want = _nes(file)
        assert _ru_bytes(ticked.nes_ru) == _ru_bytes(want.nes_ru), slot
        ours = ticked.nes_ru
        compared += 1
        if slot == 1519:  # the boundary: Haskell's rewards paid, with vibe's update
            assert ticked.nes_es.es_chain_account_state == want.nes_es.es_chain_account_state
            assert _accounts(ticked) == _accounts(want)
            assert ticked.nes_es.es_non_myopic == want.nes_es.es_non_myopic
            pre = _nes(prev_file)
            assert _accounts(ticked) != _accounts(pre)  # some reward was paid
    assert compared == len(META["blocks"])


def test_haskells_own_complete_update_re_encodes_byte_for_byte() -> None:
    """(a) The ``Complete`` Haskell's pulser made at 1462: decoded, then written back."""
    raw = _raw("block-1462.nes.cbor")
    nes = nes_codec.decode_new_epoch_state(raw, CONWAY)
    assert isinstance(nes.nes_ru, Complete)
    ru = nes.nes_ru.reward_update
    assert ru.rs and ru.delta_r.delta != 0 and ru.delta_t.delta > 0
    assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw


@pytest.mark.parametrize("tick", META.get("ticks", []), ids=lambda t: t["name"])
def test_a_tick_without_a_block_equals_haskells_whole_state(tick: dict[str, Any]) -> None:
    """``applyChainTick`` of Haskell's state after a block, compared as the whole state."""
    src = (
        "pre.nes.cbor"
        if tick["after"] == META["start"]["slot"]
        else f"block-{tick['after']}.nes.cbor"
    )
    pre = _typed_with_versions(_nes(src))
    ticked = apply_tick_no_events(devnet_globals(tick["after"]), pre, tick["tick_slot"])
    raw = _raw(f"tick-{tick['name']}.nes.cbor")
    assert _ru_bytes(ticked.nes_ru) == _ru_bytes(
        nes_codec.decode_new_epoch_state(raw, CONWAY).nes_ru
    )
    assert nes_codec.encode_new_epoch_state(ticked, CONWAY) == raw


# ---------------------------------------------------------------------------
# The same with the state store
# ---------------------------------------------------------------------------


def _stored(name: str, store: Any) -> Any:
    raw = _raw(name)
    plain = nes_codec.decode_new_epoch_state(raw, CONWAY)
    nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store=store)
    assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw
    return nes, plain


def test_pulses_of_a_store_loaded_pulser_equal_haskells(tmp_path: Path) -> None:
    """A ``Pulsing`` decoded into the store (balance and ``fvAddrsRew`` in a ``rupd``
    group) pulses to Haskell's next states.
    """
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.snapshots import FrozenMap, FrozenSet, ledger_state_groups

    with StateStore.open(tmp_path) as store:
        nes, _plain = _stored("block-1417.nes.cbor", store)
        ru = nes.nes_ru
        assert isinstance(ru, Pulsing)
        assert isinstance(ru.pulser.balance, FrozenMap)
        assert isinstance(ru.pulser.free_vars.fv_addrs_rew, FrozenSet)
        assert ru.pulser.balance.group.gid in ledger_state_groups(nes)
        for slot in (1419, 1432, 1451, 1462):
            ru, _event = pulse_step(ru)
            assert _ru_bytes(ru) == _ru_bytes(_nes(f"block-{slot}.nes.cbor").nes_ru), slot


def test_start_step_on_a_store_loaded_state_equals_haskells(tmp_path: Path) -> None:
    """``startStep`` on the state before 1417 loaded into the store: the go snapshot and the
    accounts are store tables, the pulser's balance is the go snapshot's own table and
    ``fvAddrsRew`` a frozen copy of the account keys.
    """
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.snapshots import FrozenMap, FrozenSet

    with StateStore.open(tmp_path) as store:
        nes, plain = _stored("block-1399.nes.cbor", store)
        typed = _typed_with_versions(
            nes, plain.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw
        )
        g = devnet_globals(1399)
        go = typed.nes_es.es_snapshots.ss_stake_go.gs_snap_shot.ss_active_stake.un_active_stake
        assert isinstance(go, FrozenMap)
        ru = start_step(
            g.epoch_info.epoch_info_size(2),
            typed.nes_bprev,
            typed.nes_es,
            Coin(g.max_lovelace_supply),
            g.active_slot_coeff,
            g.security_parameter,
        )
        assert ru.pulser.balance is go  # unActiveStake activeStake, shared
        assert isinstance(ru.pulser.free_vars.fv_addrs_rew, FrozenSet)
        assert _ru_bytes(ru) == _ru_bytes(_nes("block-1417.nes.cbor").nes_ru)
        ru2, _ = pulse_step(ru)
        assert _ru_bytes(ru2) == _ru_bytes(_nes("block-1419.nes.cbor").nes_ru)


def test_rupd_reads_the_pre_tick_state_not_newepochs_result() -> None:
    """``RupdEnv bprev es`` is bound from TICK's *input* ``nes0`` (Tick.hs:260, :275),
    not from NEWEPOCH's ``nes1``. A NEWEPOCH that changes what ``startStep`` reads (the
    blocks made and the reserves) leaves vibe's start at 1417 equal to Haskell's, and
    ``startStep`` on the changed values would differ (the change is observable).
    """
    from vibe.cardano.ledger.core.base_types import BlocksMade
    from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_transition
    from vibe.cardano.ledger.eras.shelley.rules.tick import TICK
    from vibe.cardano.ledger.small_steps import (
        GLOBAL_ASSERTION_POLICY,
        STS,
        TRC,
        VALIDATE_NONE,
        ApplySTSOpts,
        EventPolicy,
        Rule,
        apply_sts_opts_result,
    )

    def shifted(nes: Any) -> Any:
        es = nes.nes_es
        cas = dataclasses.replace(
            es.es_chain_account_state,
            cas_reserves=Coin(es.es_chain_account_state.cas_reserves.un_coin // 2),
        )
        return dataclasses.replace(
            nes,
            nes_bprev=BlocksMade({}),
            nes_es=dataclasses.replace(es, es_chain_account_state=cas),
        )

    class _ShiftingNewEpoch(STS):
        name = "NEWEPOCH"

        @classmethod
        def transition_rules(cls) -> Any:
            def rule(r: Rule) -> Any:
                ctx = r.judgment_context()
                return shifted(
                    new_epoch_transition(r.lift_sts(lambda g: g), ctx.state, ctx.signal)
                )

            return (rule,)

    class _Tick(TICK):
        newepoch = _ShiftingNewEpoch

    nes0 = _typed_with_versions(_nes("block-1399.nes.cbor"))
    g = devnet_globals(1399)
    res = apply_sts_opts_result(
        _Tick,
        ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_NONE, EventPolicy.EVENT_POLICY_RETURN),
        TRC((), nes0, 1417),
        g,
    )
    want = _ru_bytes(_nes("block-1417.nes.cbor").nes_ru)
    assert _ru_bytes(res.state.nes_ru) == want
    assert res.state.nes_bprev == BlocksMade({})  # NEWEPOCH's change did happen
    nes1 = shifted(nes0)
    from_nes1 = start_step(
        g.epoch_info.epoch_info_size(2),
        nes1.nes_bprev,
        nes1.nes_es,
        Coin(g.max_lovelace_supply),
        g.active_slot_coeff,
        g.security_parameter,
    )
    assert _ru_bytes(from_nes1) != want
