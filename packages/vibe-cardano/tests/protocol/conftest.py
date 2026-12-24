"""Test configuration for the protocol header tests (system m7.1, serialization)."""


def pytest_configure(config):
    # System marker for the m7.1 serialization tests (rework plan §2.1:
    # per-system separation is by directory and marker).
    config.addinivalue_line(
        "markers", "serialization: m7.1 serialization and binary-decoder tests"
    )
