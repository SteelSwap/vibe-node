"""Haskell oracles for verifying vibe-node against cardano-node 11.2.4.

* :mod:`vibe.tools.oracle.types`: the contract (value types and Protocols)
  every session verifies against (rework plan §2.2).
* :mod:`vibe.tools.oracle.toolbox`: ``DockerOracleToolbox``, the 11.2.4
  release binaries from ``infra/haskell-oracle`` run with ``docker run``.

This ``__init__`` imports nothing: importing the contract runs it, and a
contract's ancestors may import only contracts (tests/contracts).
"""
