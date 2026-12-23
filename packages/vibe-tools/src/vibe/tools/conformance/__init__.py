"""vibe.tools.conformance — test-layout guard, divergence registry, golden corpus.

Infrastructure that keeps the test tree honest during the M7 rework:

* :mod:`~vibe.tools.conformance.layout_guard` freezes the legacy
  repo-root test directories so nothing new lands there.
* :mod:`~vibe.tools.conformance.divergences` is the pytest plugin that turns
  registered Haskell divergences into strict xfails and enforces the
  no-silent-skip policy for oracle tests.
* :mod:`~vibe.tools.conformance.golden` enumerates every vendored Haskell
  golden file and checks one against vibe's registered codec adapters.
"""
