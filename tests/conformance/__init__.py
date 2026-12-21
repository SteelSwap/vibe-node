# Conformance tests: vibe-node checked against the Haskell cardano-node 11.2.4.
#
# The oracle is the Haskell oracle toolbox (infra/haskell-oracle): the official
# 11.2.4 release binaries run with `docker run --rm`. Tests that need it are
# marked `oracle` and skip when the image is missing (under --require-oracles
# that skip is a failure). See docs/reference/testing.md.
#
#   docker load -i haskell-oracle-11.2.4-<arch>.tar   # or build infra/haskell-oracle
#   uv run pytest tests/conformance -m oracle
