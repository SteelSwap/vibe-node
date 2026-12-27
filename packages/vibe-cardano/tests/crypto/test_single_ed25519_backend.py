"""CRYPTO-14: one Ed25519 backend, and fixed-size keys and signatures at decode (M7.1.10b).

Haskell has one ``DSIGN`` algorithm for Ed25519, ``Ed25519DSIGN`` on libsodium
(cardano-base c42ce806, cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs), and
its keys and signatures decode with ``decodeFixedSized`` (Ed25519.hs:356-375): a wrong
length is a decode error, never a failed verification. The review (CRYPTO-14) found
three backends in vibe-node (PyNaCl, ``cryptography``'s OpenSSL and pycardano's) and no
fixed-size decode. Now:

* every source file signs and verifies through ``vibe.cardano.crypto.dsign`` (PyNaCl on
  libsodium; ``tests/crypto/test_ed25519_differential.py`` holds its verdicts to the
  pinned IOG libsodium build). This test scans every ``packages/*/src`` file: only
  ``crypto/dsign.py`` imports ``nacl``, nothing imports another Ed25519 library, and
  nothing calls pycardano's signing keys or a ``.verify``/``.sign`` method. Byron's
  ``verifySignatureRaw`` is cardano-crypto's ``CC.verify``, not libsodium, in Haskell
  too: ``ledger/eras/byron/signing.py`` asks ``dsign.ed25519_verify`` first and
  decides libsodium's rejections again with the rules measured on the 11.2.4 node
  (m7.3.8d; ``docs/specs/gaps/consensus.md``, "Byron block integrity");
* the fixed-size decode is the decoder's: ``WitVKey`` and ``BootstrapWitness`` refuse a
  key other than 32 bytes and a signature other than 64 (the fork's ``decodeFixedSized``
  and vibe's ``tx_wits.check_tx_wits``), shown by the oracle rows in
  ``tests/ledger/eras/conway/test_tx_wits.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

ROOT = Path(__file__).resolve().parents[4]
SOURCES = sorted(ROOT.glob("packages/*/src/**/*.py"))
DSIGN = ROOT / "packages/vibe-cardano/src/vibe/cardano/crypto/dsign.py"
OTHER_ED25519 = ("cryptography", "pysodium", "ed25519", "pure25519", "nacl")
PYCARDANO_SIGNERS = ("SigningKey", "ExtendedSigningKey", "PaymentSigningKey", "StakeSigningKey")


def backend_uses(source: str, path: str, allow_nacl: bool = False) -> list[str]:
    """Every Ed25519 backend use in ``source``: imports and signer calls."""
    found = []
    for node in ast.walk(ast.parse(source, path)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            mods = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
            )
            for mod in mods:
                top = mod.split(".")[0]
                if top in OTHER_ED25519 and not (allow_nacl and top == "nacl"):
                    found.append(f"{path}:{node.lineno} imports {mod}")
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("pycardano"):
                for a in node.names:
                    if a.name.endswith(PYCARDANO_SIGNERS):
                        found.append(f"{path}:{node.lineno} imports pycardano's {a.name}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("sign", "verify") and not allow_nacl:
                found.append(f"{path}:{node.lineno} calls .{node.func.attr}()")
    return found


def test_one_ed25519_backend_in_the_sources() -> None:
    assert DSIGN in SOURCES and len(SOURCES) > 100
    uses = []
    for path in SOURCES:
        rel = str(path.relative_to(ROOT))
        uses += backend_uses(path.read_text(), rel, allow_nacl=path == DSIGN)
    assert uses == []


def test_dsign_is_the_nacl_importer() -> None:
    """The exception is used: ``dsign.py`` is where PyNaCl comes in."""
    assert any("imports nacl" in u for u in backend_uses(DSIGN.read_text(), "dsign.py"))


@pytest.mark.parametrize(
    "planted",
    [
        "import nacl.signing",
        "from cryptography.hazmat.primitives.asymmetric import ed25519",
        "def f():\n    import pysodium",
        "from pycardano.key import PaymentSigningKey",
        "from pycardano import ExtendedSigningKey",
        "def f(k, m):\n    return k.sign(m)",
        "def f(vk, s, m):\n    return vk.verify(s, m)",
    ],
)
def test_the_scan_catches_a_second_backend(planted: str) -> None:
    """Mutation check: each way a second backend could come back is found."""
    assert backend_uses(planted, "planted.py")
