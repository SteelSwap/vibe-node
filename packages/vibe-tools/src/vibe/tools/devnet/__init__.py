"""Devnet acceptance harness helpers (infra/devnet/scripts).

* :mod:`vibe.tools.devnet.killcycle`: the host side of
  ``infra/devnet/scripts/killcycle.sh`` (seeded kill schedule, the ChainDB
  adoption trace parser, resync and convergence checks, ``cycles.jsonl`` and
  ``report.json``). Standard library only: it runs on the devnet host's own
  python3 (3.10 or later), outside the containers.
* :mod:`vibe.tools.devnet.killcheck`: the checker the harness runs inside the
  vibe-node image over the stopped node's volume, mounted read-only.

This ``__init__`` imports nothing.
"""
