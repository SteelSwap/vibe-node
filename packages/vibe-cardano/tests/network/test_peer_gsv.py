"""PeerGSV and the keep-alive GSV registry against Haskell.

Haskell (ouroboros-network f4bf3dd0, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.DeltaQ`` (ouroboros-network/lib/Ouroboros/Network/DeltaQ.hs):
  ``GSV`` and its ``Semigroup`` (:173-180), ``ballisticGSV`` (:190-194),
  ``gsvTrailingEdgeArrive`` (:228-229), ``PeerGSV`` and its EWMA ``Semigroup``
  (:238-281), ``gsvRequestResponseDuration`` (:303-311), ``defaultGSV``
  (:314-321) and ``fromSample`` (:323-331).
* ``Ouroboros.Network.KeepAlive.Registry``
  (ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs:28-109).
* the sample update of ``keepAliveClient``
  (ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:79-92) and its
  convergence property ``prop_keepAlive_convergence``
  (ouroboros-network/tests/lib/Test/Ouroboros/Network/KeepAlive.hs:151-192).

Time is ``DiffTime``: a ``Pico`` fixed-point number. GHC base's ``Data.Fixed``
defines ``MkFixed a * MkFixed b = MkFixed (div (a * b) res)`` and
``MkFixed a / MkFixed b = MkFixed (div (a * res) b)`` with ``res = 10^12`` and
``div`` flooring, so the expected values below are computed in whole
picoseconds with floor division.
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.cardano.network.peer_gsv import (
    DEFAULT_GSV,
    GSV,
    PICO,
    PeerGSV,
    PeerGSVRegistry,
    ballistic_gsv,
    from_sample,
    gsv_request_response_duration,
    gsv_trailing_edge_arrive,
)

S = PICO  # one second in picoseconds


def test_default_gsv() -> None:
    """defaultGSV: G 500e-3 s, S 2e-6 s per byte, V 0, sampleTime Time 0."""
    g = ballistic_gsv(5 * 10**11, 2 * 10**6, 0)
    assert DEFAULT_GSV == PeerGSV(sample_time=0, outbound=g, inbound=g)


def test_from_sample() -> None:
    """fromSample: G is half the round trip; the sample time is the start."""
    p = from_sample(3 * S, 3 * S + S // 4, 2)
    assert p.sample_time == 3 * S
    assert p.outbound == p.inbound == GSV(g=S // 8, s=2 * 10**6, v=0)


def test_from_sample_halves_with_pico_floor() -> None:
    """(end - start) / 2 on Pico: div (3 * res) (2 * res) = 1 ps."""
    assert from_sample(0, 3, 0).outbound.g == 1


def test_gsv_semigroup_adds_components() -> None:
    """Semigroup GSV: G, S and V add (DeltaQ.hs:179-180)."""
    a, b = GSV(g=1, s=2, v=3), GSV(g=10, s=20, v=30)
    assert a.combine(b) == GSV(g=11, s=22, v=33)


def test_ewma_half_step() -> None:
    """Interval 500 s: alpha = 0.5, so G moves half way from the old to the new value."""
    old = PeerGSV(100 * S, GSV(S // 2, 7, 8), GSV(S // 2, 7, 8))
    new = PeerGSV(600 * S, GSV(S // 10, 2 * 10**6, 0), GSV(S // 10, 2 * 10**6, 0))
    got = new.combine(old)
    assert got.sample_time == 600 * S
    # updateG keeps the new S and V and moves G: g0 + alpha * (g1 - g0).
    assert got.outbound == GSV(3 * S // 10, 2 * 10**6, 0)
    assert got.inbound == GSV(3 * S // 10, 2 * 10**6, 0)


def test_ewma_floors_like_pico_multiplication() -> None:
    """The step alpha * (g1 - g0) = div (5e11 * -3) 1e12 = -2, so g = 3 - 2 = 1 ps (not 2)."""
    old = PeerGSV(0, GSV(3, 0, 0), GSV(3, 0, 0))
    new = PeerGSV(500 * S, GSV(0, 0, 0), GSV(0, 0, 0))
    assert new.combine(old).outbound.g == 1


def test_ewma_alpha_is_capped_at_one() -> None:
    """Capped: alpha = (interval / 1000) `min` 1, so after 1000 s the old value is gone."""
    old = PeerGSV(0, GSV(S, 0, 0), GSV(S, 0, 0))
    new = PeerGSV(2000 * S, GSV(S // 4, 0, 0), GSV(S // 4, 0, 0))
    assert new.combine(old).outbound.g == S // 4


def test_ewma_small_interval_rounds_alpha_down() -> None:
    """1 ps / 1000 s is 0 in Pico: the old G stays."""
    old = PeerGSV(0, GSV(S, 0, 0), GSV(S, 0, 0))
    new = PeerGSV(1, GSV(0, 0, 0), GSV(0, 0, 0))
    assert new.combine(old).outbound.g == S


def test_ewma_is_not_commutative() -> None:
    """The new value must come first; reversed, alpha is negative and not guarded."""
    old = PeerGSV(100 * S, GSV(S // 2, 0, 0), GSV(S // 2, 0, 0))
    new = PeerGSV(0, GSV(S // 10, 0, 0), GSV(S // 10, 0, 0))
    # interval = -100 s, alpha = -0.1: g = 0.5 + (-0.1)(0.1 - 0.5) = 0.54 s
    assert new.combine(old).outbound.g == 54 * S // 100


def test_trailing_edge_and_request_response_duration() -> None:
    """The gsvRequestResponseDuration defaultGSV 100 1000 = (0.5 + 2e-4) + (0.5 + 2e-3) s."""
    assert gsv_trailing_edge_arrive(GSV(5, 2, 1), 10) == 26
    assert gsv_request_response_duration(DEFAULT_GSV, 100, 1000) == 1_002_200_000_000


# ---------------------------------------------------------------------------
# Registry (Registry.hs) and the keep-alive sample update (KeepAlive.hs:79-92)
# ---------------------------------------------------------------------------


async def test_bracket_registers_default_then_removes() -> None:
    reg = PeerGSVRegistry()
    async with reg.bracket("p"):
        assert reg.read_peer_gsvs() == {"p": DEFAULT_GSV}
    assert reg.read_peer_gsvs() == {}


async def test_register_waits_for_the_previous_client() -> None:
    """register: check (peer `Map.notMember` dr) blocks until the old entry is gone."""
    reg = PeerGSVRegistry()
    await reg.register("p")
    second = asyncio.create_task(reg.register("p"))
    await asyncio.sleep(0.01)
    assert not second.done()
    await reg.unregister("p")
    await asyncio.wait_for(second, 1)
    assert reg.read_peer_gsvs() == {"p": DEFAULT_GSV}


async def test_add_sample_needs_a_registered_peer() -> None:
    """Haskell asserts (peer `M.member` m), then fromJust: an unregistered peer is an error."""
    reg = PeerGSVRegistry()
    with pytest.raises(KeyError):
        reg.add_sample("p", 0, S)


async def test_add_sample_replaces_the_dummy_then_combines() -> None:
    """An entry with sampleTime a == Time 0 is replaced; otherwise sample <> a."""
    reg = PeerGSVRegistry()
    async with reg.bracket("p"):
        first = reg.add_sample("p", 10 * S, 10 * S + S)
        assert first == from_sample(10 * S, 11 * S, 2)
        second = reg.add_sample("p", 510 * S, 510 * S + S // 5)
        assert second == from_sample(510 * S, 510 * S + S // 5, 2).combine(first)
        assert second.outbound.g == (S // 2 + S // 10) // 2  # alpha 0.5
        assert reg.read_peer_gsvs()["p"] == second


async def test_add_sample_at_time_zero_is_replaced_again() -> None:
    """A first sample that starts at Time 0 looks like the dummy, so the next replaces it."""
    reg = PeerGSVRegistry()
    async with reg.bracket("p"):
        reg.add_sample("p", 0, S)
        got = reg.add_sample("p", 11 * S, 11 * S + S // 2)
        assert got == from_sample(11 * S, 11 * S + S // 2, 2)


async def test_read_peer_gsvs_intersects_hot_peers() -> None:
    """readPeerGSVs: Map.intersection dqRegistry keepRegistry (Registry.hs:105-109)."""
    reg = PeerGSVRegistry()
    async with reg.bracket("a"), reg.bracket("b"):
        assert set(reg.read_peer_gsvs(hot={"b", "c"})) == {"b"}
        assert set(reg.read_peer_gsvs()) == {"a", "b"}


@pytest.mark.parametrize("delay_ms", [1, 37, 250, 1000])
async def test_keep_alive_convergence(delay_ms: int) -> None:
    """prop_keepAlive_convergence (Test/Ouroboros/Network/KeepAlive.hs:151-192).

    IOSim starts at Time 0; the client pings, the reply comes ``nd`` later,
    then it waits the 10 s interval and pings again from ``now``. Over 1000
    samples every G is in [0, 2 nd) and the last within 5 % of nd / 2.
    """
    nd = delay_ms * S // 1000
    reg = PeerGSVRegistry()
    async with reg.bracket("client"):
        start = 0
        gs = []
        for _ in range(1000):
            p = reg.add_sample("client", start, start + nd)
            gs.append((p.outbound.g, p.inbound.g))
            start = start + nd + 10 * S
    assert all(0 <= g < 2 * nd and 0 <= h < 2 * nd for g, h in gs)
    last_g, last_h = gs[-1]
    for g in (last_g, last_h):
        assert 0.95 * nd / 2 <= g <= 1.05 * nd / 2
