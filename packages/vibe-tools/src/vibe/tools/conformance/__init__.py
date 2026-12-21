"""vibe.tools.conformance — test-layout guard and divergence registry.

Infrastructure that keeps the test tree honest during the M7 rework:

* :mod:`~vibe.tools.conformance.layout_guard` freezes the legacy
  repo-root test directories so nothing new lands there.
* :mod:`~vibe.tools.conformance.divergences` is the pytest plugin that turns
  registered Haskell divergences into strict xfails and enforces the
  no-silent-skip policy for oracle tests.
"""
