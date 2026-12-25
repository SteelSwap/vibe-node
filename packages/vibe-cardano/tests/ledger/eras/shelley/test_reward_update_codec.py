"""M7.4.15a: the typed ``nesRu`` codecs (``PulsingRewUpdate`` and the records inside it).

Against Haskell's bytes:

* the consensus disk goldens ``cardano/disk/LedgerState_{Shelley..Conway}``: their
  ``NewEpochState`` is ``exampleNewEpochState``, whose ``nesRu`` is
  ``SJust (startStep ...)``, a ``Pulsing`` update over empty snapshots
  (vendor/cardano-ledger/eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs:202-275);
  each decodes into the typed values and the whole state re-encodes byte for byte;
* the 11.2.4 ledger oracle's ticked devnet states (``reward_info`` vectors): a
  ``Pulsing`` update with real pools, likelihoods, leader rewards and delegators.

No Haskell golden at the pins holds a ``Complete`` update (``exampleNewEpochState``
is the only ``NewEpochState`` golden, and the oracle vectors stop at ``startStep``),
so ``Complete`` is checked by construction: its bytes are built by hand from
``EncCBOR PulsingRewUpdate``/``RewardUpdate`` (RewardUpdate.hs:126-133, :347-349)
and must decode and re-encode. Haskell's own version 9 bytes of ``Complete`` updates,
and its refusals of malformed terms, are the oracle probes of
tests/conformance/test_nes_ru_probe_vectors.py.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/RewardUpdate.hs
at cardano-ledger 8af7a3a9.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.rewards import Reward, RewardType
from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
from vibe.cardano.ledger.core.state_codec import cred_ord
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley import reward_update as ru
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic

REPO = Path(__file__).resolve().parents[6]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
REWARD_INFO = REPO / "tests/conformance/vectors/ledger/reward_info"

ERAS = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")
# eraProtVerLow (Era.hs:95-132): the version nesRu is written at.
VERSIONS = {"Shelley": 2, "Allegra": 3, "Mary": 4, "Alonzo": 5, "Babbage": 7, "Conway": 9}


def _enc(version: int, f, x) -> bytes:  # type: ignore[no-untyped-def]
    e = Enc(version)
    f(e, x)
    return e.result()


def _dec(version: int, raw: bytes) -> ru.PulsingRewUpdate:
    return decode_full(version, "PulsingRewUpdate", ru.dec_pulsing_rew_update, raw)


# ---------------------------------------------------------------------------
# Consensus disk goldens
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not DISK.is_dir(), reason="vendor/ouroboros-consensus not checked out")
@pytest.mark.parametrize("era", ERAS)
def test_disk_golden_nes_ru_is_typed_and_round_trips(era: str) -> None:
    data = (DISK / f"LedgerState_{era}").read_bytes()
    st = sd.decode_disk_ledger_state(data)
    nes = st.current.current_state.shelley_ledger_state
    u = nes.nes_ru
    assert isinstance(u, ru.Pulsing), type(u)
    # startStep over emptySnapShots (PulsingReward.hs:94-212): no pools, no
    # delegators, no registered accounts; maxSupply (Coin 1000) - reserves 1000.
    snap, p = u.snapshot, u.pulser
    assert snap.rew_fees == Coin(0)
    assert dict(snap.rew_likelihoods) == {} and dict(snap.rew_leaders) == {}
    assert snap.rew_protocol_version == p.free_vars.fv_prot_ver
    assert p.pulse_size == 1
    assert p.free_vars.fv_addrs_rew == frozenset()
    assert p.free_vars.fv_total_stake == Coin(0)
    assert dict(p.free_vars.fv_pool_reward_info) == {}
    assert dict(p.balance) == {}
    assert p.ans == ru.RewardAns({}, {})
    # The typed value re-encodes to Haskell's bytes at the era's version ...
    raw = _enc(VERSIONS[era], ru.enc_pulsing_rew_update, u)
    assert _dec(VERSIONS[era], raw) == u
    # ... where the empty fvAddrsRew set has tag 258 from version 9 only.
    free = _enc(VERSIONS[era], ru.enc_free_vars, p.free_vars)
    assert free.startswith(b"\x84\xd9\x01\x02\x80" if era == "Conway" else b"\x84\x80")
    assert free in data
    # ... and the whole disk state is Haskell's, byte for byte.
    assert sd.encode_disk_ledger_state(st) == data


# ---------------------------------------------------------------------------
# Oracle devnet vectors: Pulsing with real contents
# ---------------------------------------------------------------------------


def _reward_info_vectors() -> list[dict]:  # type: ignore[type-arg]
    meta = REWARD_INFO / "reward_info.meta.json"
    return json.loads(meta.read_text())["vectors"] if meta.is_file() else []


RI = _reward_info_vectors()


@pytest.mark.skipif(not RI, reason="reward-info vectors not present")
@pytest.mark.parametrize("v", RI, ids=[x["file"] for x in RI])
def test_oracle_pulsing_state_round_trips(v: dict) -> None:  # type: ignore[type-arg]
    raw = (REWARD_INFO / v["file"]).read_bytes()
    nes = nes_codec.decode_new_epoch_state(raw)
    u = nes.nes_ru
    assert isinstance(u, ru.Pulsing)
    p = u.pulser
    assert len(p.free_vars.fv_pool_reward_info) >= 3
    assert len(u.snapshot.rew_likelihoods) >= 3 and u.snapshot.rew_leaders
    # startStep's balance is the go snapshot's active stake (PulsingReward.hs:205-210).
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot
    assert dict(p.balance) == dict(go.ss_active_stake.un_active_stake)
    assert p.ans == ru.RewardAns({}, {})
    assert nes_codec.encode_new_epoch_state(nes) == raw


# ---------------------------------------------------------------------------
# Complete, and the version-dependent encodings, by construction
# ---------------------------------------------------------------------------

POOL_A = KeyHash(bytes(range(28)))
POOL_B = KeyHash(bytes(range(1, 29)))
KEY = KeyHashObj(KeyHash(b"\x0a" * 28))  # type: ignore[arg-type]
SCRIPT = ScriptHashObj(b"\x0b" * 28)  # type: ignore[arg-type]
LEADER = Reward(RewardType.LEADER_REWARD, POOL_A, Coin(7))
MEMBER = Reward(RewardType.MEMBER_REWARD, POOL_B, Coin(5))


def _complete() -> ru.Complete:
    nm = NonMyopic({POOL_A: (0.5, -1.25)}, Coin(99))
    return ru.Complete(
        ru.RewardUpdate(
            DeltaCoin(-3),
            DeltaCoin(-40),
            {KEY: (LEADER, MEMBER), SCRIPT: (MEMBER,)},
            DeltaCoin(-2),
            nm,
        )
    )


def _complete_bytes(set_tag: bytes) -> bytes:
    """``Sum Complete 1 !> To (RewardUpdate dt dr rs df nm)``, written out by hand."""

    def reward(r: Reward) -> bytes:
        amount = r.reward_amount.un_coin.to_bytes(1, "big")
        return b"\x83" + bytes([int(r.reward_type)]) + b"\x58\x1c" + r.reward_pool + amount

    key = b"\x82\x00\x58\x1c" + b"\x0a" * 28
    script = b"\x82\x01\x58\x1c" + b"\x0b" * 28
    rs = (
        b"\xa2"
        + script  # Ord Credential: ScriptHashObj first
        + set_tag
        + b"\x81"
        + reward(MEMBER)
        + key
        + set_tag
        + b"\x82"
        + reward(LEADER)  # Ord Reward: LeaderReward first
        + reward(MEMBER)
    )
    nm = (
        b"\x82\xa1\x58\x1c"
        + POOL_A
        + b"\x82\xfa\x3f\x00\x00\x00\xfa\xbf\xa0\x00\x00"
        + b"\x18\x63"
    )
    # deltaT -3, invert deltaR = 40, rs, invert deltaF = 2, nm
    return b"\x82\x01\x85\x22\x18\x28" + rs + b"\x02" + nm


@pytest.mark.parametrize(("version", "set_tag"), [(7, b""), (9, b"\xd9\x01\x02")])
def test_complete_round_trips(version: int, set_tag: bytes) -> None:
    raw = _complete_bytes(set_tag)
    assert _enc(version, ru.enc_pulsing_rew_update, _complete()) == raw
    assert _dec(version, raw) == _complete()


def test_reward_set_duplicates_follow_ord_reward() -> None:
    """``Ord Reward`` ignores the amount: two leader rewards of one pool are one element.

    Version 9 rejects the pair (``decodeSetLikeEnforceNoDuplicates``); below it the
    later one wins (``Set.fromList``).
    """
    later = Reward(RewardType.LEADER_REWARD, POOL_A, Coin(8))
    dup = (
        b"\x82\x01\x85\x00\x00\xa1\x82\x00\x58\x1c"
        + b"\x0a" * 28
        + b"\x82"
        + b"\x83\x01\x58\x1c"
        + POOL_A
        + b"\x07"
        + b"\x83\x01\x58\x1c"
        + POOL_A
        + b"\x08"
        + b"\x00\x82\xa0\x00"
    )
    got = _dec(7, dup)
    assert isinstance(got, ru.Complete)
    assert dict(got.reward_update.rs) == {KEY: (later,)}
    with pytest.raises(DecoderError, match="Final number of elements"):
        _dec(9, dup)


def test_pulsing_rew_update_rejects_an_unknown_tag() -> None:
    with pytest.raises(DecoderError, match="not a valid key"):
        _dec(9, b"\x82\x02\x00")


def test_pulsing_by_construction_round_trips_at_both_versions() -> None:
    """A non-empty ``Pulsing``: maps in ascending ``Ord``, the set tagged at 9 only."""
    swd = StakeWithDelegation(unsafe_non_zero(CompactCoin(12)), POOL_A)
    snap = ru.RewardSnapShot(
        Coin(1),
        ProtVer(9, 0),
        NonMyopic({}, Coin(0)),
        Coin(2),
        Coin(3),
        Coin(4),
        {POOL_B: (0.0,) * 30, POOL_A: (1.0,)},
        {KEY: (LEADER,)},
    )
    free = ru.FreeVars(frozenset({KEY, SCRIPT}), Coin(1000), ProtVer(9, 0), {})
    p = ru.RewardPulser(1, free, {KEY: swd, SCRIPT: swd}, ru.RewardAns({KEY: MEMBER}, {}))
    u = ru.Pulsing(snap, p)
    for version in (7, 9):
        raw = _enc(version, ru.enc_pulsing_rew_update, u)
        assert _dec(version, raw) == u
        assert _enc(version, ru.enc_pulsing_rew_update, _dec(version, raw)) == raw
    fv7 = _enc(7, ru.enc_free_vars, free)
    fv9 = _enc(9, ru.enc_free_vars, free)
    assert fv7.startswith(b"\x84\x82\x82\x01") and fv9.startswith(b"\x84\xd9\x01\x02\x82\x82\x01")
    assert sorted([KEY, SCRIPT], key=cred_ord) == [SCRIPT, KEY]
    # a likelihood above 23 weights is an indefinite StrictSeq
    lk = _enc(9, ru.enc_reward_snap_shot, snap)
    assert b"\x9f" + b"\xfa\x00\x00\x00\x00" * 30 + b"\xff" in lk
