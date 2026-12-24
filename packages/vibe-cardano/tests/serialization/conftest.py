"""Test configuration for the serialization tests (system m7.1)."""


def pytest_configure(config):
    # System marker for the m7.1 serialization tests (rework plan §2.1: per-system
    # separation is by directory and marker, ``pytest -m serialization``).
    config.addinivalue_line(
        "markers", "serialization: m7.1 serialization and binary-decoder tests"
    )
