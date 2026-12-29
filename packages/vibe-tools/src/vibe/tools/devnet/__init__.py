"""Devnet acceptance harness helpers (infra/devnet/scripts).

* :mod:`vibe.tools.devnet.killcycle`: the host side of
  ``infra/devnet/scripts/killcycle.sh`` (seeded kill schedule, the ChainDB
  adoption trace parser, resync and convergence checks, ``cycles.jsonl`` and
  ``report.json``). Standard library only: it runs on the devnet host's own
  python3 (3.10 or later), outside the containers.
* :mod:`vibe.tools.devnet.killcheck`: the checker the harness runs inside the
  vibe-node image over the stopped node's volume, mounted read-only.
* :mod:`vibe.tools.devnet.battery`: the runner of
  ``infra/devnet/scripts/battery.sh`` (a TOML manifest of ordered steps on one
  devnet: the env guard, voiding, the records). Standard library only, on the
  devnet host's own python3 (3.11 or later, for tomllib).
* :mod:`vibe.tools.devnet.sync_measure`: the host side of the battery step
  ``battery_steps/sync_measure.sh`` (M7.8.9): vibe joins a running devnet and
  syncs with a mirrored payment load; blocks a second and memory per window.

This ``__init__`` imports nothing.
"""
