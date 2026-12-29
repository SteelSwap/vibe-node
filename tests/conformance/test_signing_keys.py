"""No signing key is tracked outside an explicit allowlist.

The repository commits no keys, credentials or node signing keys. The one
exception, ruled by Elder Millenial on 2026-12-28, is throwaway test keys that
control nothing and that a test needs as inputs:

* the three pools of the private 104-block re-signing test chain (M7.0.11c,
  ``tests/conformance/vectors/block/devnet-resign-chain/keys/``; its README
  says why the re-signing tests need them), and
* the throwaway KES key of the crypto tests' cardano-cli fixtures.

Every tracked file (``git ls-files``, so the vendored submodules' own trees
are not scanned) is checked two ways, so a renamed key is caught too:

* its name ends in ``.skey`` (cardano-cli's signing-key files), or
* it is a cardano-cli text envelope (a JSON object with ``type`` and
  ``cborHex``) whose ``type`` names a signing key (``...SigningKey...``, as
  ``StakePoolSigningKey_ed25519``, ``VrfSigningKey_PraosVRF`` and
  ``KesSigningKey_ed25519_kes_2^6`` do).

Verification keys (``.vkey``), opcerts and counters are public and allowed
anywhere. A signing key at any other path fails this test: delete it, or, for
a new throwaway test key, get Elder's ruling and add it to :data:`ALLOWED`
with a README next to it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

RESIGN_KEYS = "tests/conformance/vectors/block/devnet-resign-chain/keys"

#: Every signing key the repository may track (Elder's ruling, 2026-12-28).
ALLOWED: frozenset[str] = frozenset(
    {
        *(
            f"{RESIGN_KEYS}/pool{i}/{kind}.skey"
            for i in (1, 2, 3)
            for kind in ("cold", "kes", "vrf")
        ),
        "packages/vibe-cardano/tests/crypto/fixtures/cardano-cli/throwaway.kes.skey",
    }
)

#: Larger files are not read as envelopes (a cardano-cli key file is under 2 KiB).
_ENVELOPE_MAX_BYTES = 64 * 1024


def is_signing_key(path: str, data: bytes) -> bool:
    """Whether a tracked file at ``path`` with contents ``data`` is a signing key."""
    if path.lower().endswith(".skey"):
        return True
    if len(data) > _ENVELOPE_MAX_BYTES or not data.lstrip().startswith(b"{"):
        return False
    try:
        envelope = json.loads(data)
    except UnicodeDecodeError, ValueError:
        return False
    return (
        isinstance(envelope, dict)
        and isinstance(envelope.get("type"), str)
        and "cborHex" in envelope
        and "signingkey" in envelope["type"].lower()
    )


#: Index modes of tracked entries that are not file contents: a submodule's
#: gitlink and a symbolic link.
_NOT_CONTENT = ("160000", "120000")


def _tracked_files() -> list[str]:
    """Every tracked regular file, from the index (``git ls-files -s``)."""
    out = subprocess.run(
        ["git", "ls-files", "-s", "-z"], cwd=REPO, check=True, capture_output=True
    ).stdout
    files = []
    for entry in out.decode().split("\0"):
        if not entry:
            continue
        meta, rel = entry.split("\t", 1)
        if meta.split()[0] not in _NOT_CONTENT:
            files.append(rel)
    return files


def _signing_keys() -> set[str]:
    return {rel for rel in _tracked_files() if is_signing_key(rel, (REPO / rel).read_bytes())}


def test_no_signing_key_outside_the_allowlist() -> None:
    """A tracked signing key anywhere but :data:`ALLOWED` fails the suite."""
    stray = sorted(_signing_keys() - ALLOWED)
    assert not stray, (
        "signing keys are tracked outside the allowlist (never commit keys; a throwaway "
        "test key needs Elder's ruling and an ALLOWED entry): " + ", ".join(stray)
    )


def test_every_allowed_key_is_tracked_and_is_a_key() -> None:
    """No stale allowlist entry: each one is a tracked signing key."""
    missing = sorted(ALLOWED - _signing_keys())
    assert not missing, f"allowlisted signing keys not tracked (drop them from ALLOWED): {missing}"


def test_the_resign_keys_carry_their_readme() -> None:
    """The re-signing chain's keys sit next to the README that says they control nothing."""
    readme = (REPO / RESIGN_KEYS / "README.md").read_text()
    assert "throwaway test keys" in readme
    assert "They control nothing." in readme


@pytest.mark.parametrize(
    ("path", "data", "expected"),
    [
        ("a/pool.skey", b"", True),
        ("a/POOL.SKEY", b"", True),
        (
            "a/renamed.json",
            b'{"type": "StakePoolSigningKey_ed25519", "description": "", "cborHex": "5820"}',
            True,
        ),
        ("a/vrf", b'{"type": "VrfSigningKey_PraosVRF", "cborHex": "5840"}', True),
        ("a/kes.txt", b' \n{"type": "KesSigningKey_ed25519_kes_2^6", "cborHex": "59"}', True),
        ("a/cold.vkey", b'{"type": "StakePoolVerificationKey_ed25519", "cborHex": "5820"}', False),
        ("a/opcert.cert", b'{"type": "NodeOperationalCertificate", "cborHex": "82"}', False),
        ("a/no_hex.json", b'{"type": "StakePoolSigningKey_ed25519"}', False),
        ("a/test.py", b'ENVELOPE = {"type": "PaymentSigningKeyShelley_ed25519"}', False),
        ("a/list.json", b'[{"type": "PaymentSigningKeyShelley_ed25519", "cborHex": "58"}]', False),
        ("a/binary.bin", b"\xff\xfe{", False),
    ],
)
def test_the_detector(path: str, data: bytes, expected: bool) -> None:
    assert is_signing_key(path, data) is expected
