"""Ledger test configuration."""


def pytest_configure(config):
    # The repo-wide ``oracle`` marker and --require-oracles policy arrive with
    # m7.0.3; registering the marker here too is harmless once that lands.
    config.addinivalue_line(
        "markers", "oracle: needs a live Haskell 11.2.4 oracle; skipped until m7.0.8"
    )
