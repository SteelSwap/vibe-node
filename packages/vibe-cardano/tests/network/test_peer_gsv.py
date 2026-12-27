"""PeerGSV against Haskell.

Haskell (ouroboros-network f4bf3dd0, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.DeltaQ`` (ouroboros-network/lib/Ouroboros/Network/DeltaQ.hs):
  ``GSV`` and its ``Semigroup`` (:173-180), ``ballisticGSV`` (:190-194),
  ``gsvTrailingEdgeArrive`` (:228-229), ``PeerGSV`` and its EWMA ``Semigroup``
  (:238-281), ``gsvRequestResponseDuration`` (:303-311), ``defaultGSV``
  (:314-321) and ``fromSample`` (:323-331).

The registry (``KeepAliveRegistry``), the keep-alive sample update and its
convergence property are tested in ``test_keepalive_registry.py``.

Time is ``DiffTime``: a ``Pico`` fixed-point number. GHC base's ``Data.Fixed``
defines ``MkFixed a * MkFixed b = MkFixed (div (a * b) res)`` and
``MkFixed a / MkFixed b = MkFixed (div (a * res) b)`` with ``res = 10^12`` and
``div`` flooring, so the expected values below are computed in whole
picoseconds with floor division.
"""

from __future__ import annotations

from vibe.cardano.network.peer_gsv import (
    DEFAULT_GSV,
    GSV,
    PICO,
    PeerGSV,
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
