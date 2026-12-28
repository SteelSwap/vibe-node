"""M7.4.15b: the memory a decoded reward pulser holds, in RAM and in the state store.

A ``Pulsing`` reward update (``nesRu``) carries the pulser's balance (every delegator of
the go snapshot not yet rewarded: ``VMap (Credential Staking) StakeWithDelegation``) and
``fvAddrsRew`` (every registered credential), so a LedgerDB snapshot taken mid-epoch
holds both. Decoded without a store they are Python ``dict``/``frozenset`` objects; decoded
into the state store (``Interns(store)``, as a snapshot load does) they go to a ``rupd``
group (``state_store.snapshots.dec_pulser_into_store``) and the record holds a
``FrozenMap``/``FrozenSet`` view.

**Method.** One synthetic ``Pulsing`` update with ``N`` delegators (all delegated to 100
pools, all registered), encoded by vibe at Conway's version. Each decode runs under
``tracemalloc`` (the Python heap; SQLite's own page cache is not Python memory and is
bounded by the store's ``cache_size``): *retained* is the traced memory still allocated
while the decoded value is held, minus before; *peak* is ``tracemalloc``'s peak. Then
one ``pulseStep`` of the store-backed pulser (``pulseSize = ceil (N / 4k)``, k = 2160) is
measured the same way. ``python tests/benchmark/test_bench_rupd_pulser.py N`` prints the
numbers for any ``N``; the test runs ``N = 50 000`` and checks the store-backed decode
retains under a tenth of the in-RAM one.

Haskell: ``RewardPulser``/``RSLP`` and its codec, eras/shelley/impl/src/Cardano/Ledger/
Shelley/RewardUpdate.hs:284-338 (cardano-ledger 8af7a3a9).
"""

from __future__ import annotations

import gc
import math
import sys
import tempfile
import tracemalloc
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj
from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
from vibe.cardano.ledger.core.state_codec import Interns
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic
from vibe.cardano.ledger.eras.shelley.pulsing_reward import pulse_size, pulse_step
from vibe.cardano.ledger.eras.shelley.reward_update import (
    FreeVars,
    Pulsing,
    RewardAns,
    RewardPulser,
    RewardSnapShot,
    dec_pulsing_rew_update,
    enc_pulsing_rew_update,
)

pytestmark = pytest.mark.slow

K = 2160  # mainnet's security parameter


def synthetic(n: int) -> bytes:
    """The CBOR of a ``Pulsing`` update over ``n`` delegators (nothing pulsed yet)."""
    pools = [KeyHash(i.to_bytes(4, "big") * 7) for i in range(100)]
    creds = [key_hash_obj(KeyHash(i.to_bytes(8, "big") + b"\x5a" * 20)) for i in range(n)]
    balance = {
        c: StakeWithDelegation(unsafe_non_zero(CompactCoin(1_000_000 + i)), pools[i % 100])
        for i, c in enumerate(creds)
    }
    pv = ProtVer(10, 0)
    snap = RewardSnapShot(Coin(0), pv, NonMyopic({}, Coin(0)), Coin(1), Coin(1), Coin(0), {}, {})
    free = FreeVars(frozenset(creds), Coin(10**15), pv, {})
    u = Pulsing(snap, RewardPulser(pulse_size(n, K), free, balance, RewardAns({}, {})))
    e = Encoder(Version(9))
    enc_pulsing_rew_update(e, u)
    return e.result()


def _traced(fn: Any) -> tuple[Any, int, int]:
    """``fn()``'s result, the traced bytes it retains and the traced peak."""
    gc.collect()
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    out = fn()
    gc.collect()
    now, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return out, now - before, peak - before


def measure(n: int) -> dict[str, int]:
    """Retained and peak traced bytes of each decode, and of one stored pulse."""
    from vibe.cardano.ledger.state_store import StateStore

    raw = synthetic(n)
    ram, ram_kept, ram_peak = _traced(lambda: dec_pulsing_rew_update(VersionedDecoder(raw, 9)))
    assert len(ram.pulser.balance) == n
    del ram
    with tempfile.TemporaryDirectory() as tmp, StateStore.open(Path(tmp)) as store:
        stored, kept, peak = _traced(
            lambda: dec_pulsing_rew_update(VersionedDecoder(raw, 9), Interns(store))
        )
        assert len(stored.pulser.balance) == n
        e = Encoder(Version(9))
        enc_pulsing_rew_update(e, stored)
        assert e.result() == raw  # the same bytes back, streamed from the store
        pulsed, pulse_kept, pulse_peak = _traced(partial(pulse_step, stored))
        stored = pulsed = None  # drop the views before the store closes
    return {
        "n": n,
        "cbor_bytes": len(raw),
        "ram_retained": ram_kept,
        "ram_peak": ram_peak,
        "store_retained": kept,
        "store_peak": peak,
        "pulse_size": pulse_size(n, K),
        "pulse_retained": pulse_kept,
        "pulse_peak": pulse_peak,
    }


def test_a_store_decoded_pulser_does_not_hold_its_delegators() -> None:
    m = measure(50_000)
    per = m["ram_retained"] / m["n"]
    assert per > 200  # a dict entry, a credential and a StakeWithDelegation per delegator
    assert m["store_retained"] < m["ram_retained"] / 10
    # one pulse reads pulse_size rows: its peak is a few hundred bytes a delegator taken
    assert m["pulse_peak"] < 2_000 * m["pulse_size"] + 1_000_000


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
    r = measure(n)
    mib = lambda b: f"{b / 2**20:.1f} MiB"  # noqa: E731
    print(f"N = {n}, CBOR {mib(r['cbor_bytes'])}, pulse size {r['pulse_size']}")
    print(f"  in RAM:   retained {mib(r['ram_retained'])}, peak {mib(r['ram_peak'])}")
    print(f"  in store: retained {mib(r['store_retained'])}, peak {mib(r['store_peak'])}")
    print(f"  one pulse (store): retained {mib(r['pulse_retained'])}, peak {mib(r['pulse_peak'])}")
    print(f"  per delegator in RAM: {math.ceil(r['ram_retained'] / n)} bytes")
