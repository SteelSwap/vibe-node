"""Root conftest: load the repo-wide pytest plugins.

The crypto libraries behind the Plutus builtins are not located here. The uplc
fork loads libsecp256k1 from ``PYSECP_SO``, or else from the default loader
path (see docs/reference/testing.md, "Crypto libraries for the Plutus
builtins").
"""

# Divergence registry (strict xfails for known Haskell divergences) and the
# --require-oracles no-silent-skip policy. See docs/reference/testing.md.
pytest_plugins = ["vibe.tools.conformance.divergences"]
