"""Client for the Plutus oracle sidecar (``infra/plutus-oracle``: plutus 1.71.0.0 ``uplc``).

Test support only (rework plan §2.3 #15: the uplc sidecar is the Plutus
plug-in of the 0.2 oracle toolbox). Plutus modules 5.1–5.10 use it for their
differential checks: builtin semantics variants A–F, which the conformance
corpus (variant G only) cannot cover, mutated flat programs, and random terms.

The sidecar never runs in CI. Tests that need it carry the ``oracle`` marker
and call :func:`plutus_oracle_from_env`, which returns ``None`` when
``VIBE_PLUTUS_ORACLE_URL`` is unset; such a test skips, and the
``--require-oracles`` policy turns that skip into a failure on the hosts that
are meant to run it.

Start the sidecar with ``docker compose -f infra/plutus-oracle/compose.yml up -d --build``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Literal

import httpx

__all__ = [
    "ENV_VAR",
    "ExpectedOutcome",
    "OracleResult",
    "PlutusOracle",
    "parse_budget_expected",
    "normalise_program_text",
    "parse_expected",
    "parse_flat_expected",
    "plutus_oracle_from_env",
]

ENV_VAR = "VIBE_PLUTUS_ORACLE_URL"

ErrorClass = Literal["decode", "evaluation"] | None

# plutus-conformance's golden-file conventions
# (vendor/plutus/plutus-conformance/src/PlutusConformance/Common.hs:72-81).
SHOWN_PARSE_ERROR = "parse/decode error"
SHOWN_EVALUATION_FAILURE = "evaluation failure"
_BUDGET_RE = re.compile(r"^\(\{cpu:\s*(\d+)\s*\|\s*mem:\s*(\d+)\s*\}\)$", re.DOTALL)


@dataclass(frozen=True, slots=True)
class OracleResult:
    """What ``uplc evaluate`` reported for one program."""

    error_class: ErrorClass
    result_text: str | None
    result_flat: bytes | None
    cpu: int | None
    mem: int | None
    stderr: str


@dataclass(frozen=True, slots=True)
class ExpectedOutcome:
    """A parsed ``.expected`` golden file: an error class or an expected program."""

    error_class: ErrorClass
    program_text: str | None = None


def parse_expected(text: str) -> ExpectedOutcome:
    """Parse a conformance ``<case>.uplc.expected`` file (``expectedToProg``, Common.hs:319-325)."""
    t = text.strip()
    if t == SHOWN_PARSE_ERROR:
        return ExpectedOutcome("decode")
    if t == SHOWN_EVALUATION_FAILURE:
        return ExpectedOutcome("evaluation")
    return ExpectedOutcome(None, t)


def parse_flat_expected(raw: bytes) -> ExpectedOutcome | bytes:
    """Parse a ``<case>.flat.expected`` file: a failure marker, else flat program bytes.

    Haskell: ``decodeFlatExpected`` (Common.hs:347-353) checks the two text
    markers first.
    """
    try:
        t = raw.decode()
    except UnicodeDecodeError:
        return raw
    if t in (SHOWN_PARSE_ERROR, SHOWN_EVALUATION_FAILURE):
        return parse_expected(t)
    return raw


def normalise_program_text(text: str) -> str:
    """Collapse layout so a binder-free program prints the same however it was laid out."""
    t = re.sub(r"\s+", " ", text.strip())
    return re.sub(r"\s*\)", ")", re.sub(r"\(\s*", "(", t))


def parse_budget_expected(text: str) -> ExpectedOutcome | tuple[int, int]:
    """Parse a ``<case>.budget.expected`` file into ``(cpu, mem)`` or an error class."""
    t = text.strip()
    if t in (SHOWN_PARSE_ERROR, SHOWN_EVALUATION_FAILURE):
        return parse_expected(t)
    m = _BUDGET_RE.match(t)
    if not m:
        raise ValueError(f"unrecognised budget file: {t!r}")
    return int(m.group(1)), int(m.group(2))


class PlutusOracle:
    """Thin HTTP client for the sidecar's ``/evaluate``, ``/convert`` and ``/model`` endpoints."""

    def __init__(self, base_url: str, *, timeout: float = 300.0) -> None:
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

    def close(self) -> None:
        """Close the HTTP connection pool."""
        self._http.close()

    def __enter__(self) -> PlutusOracle:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def health(self) -> dict:
        """``GET /health``: status and the ``uplc --version`` string."""
        r = self._http.get("/health")
        r.raise_for_status()
        return r.json()

    def model(self, variant: str) -> dict:
        """``GET /model/<variant>``: ``uplc dump-cost-model`` for a semantics variant."""
        r = self._http.get(f"/model/{variant}")
        r.raise_for_status()
        return r.json()

    def convert(self, *, text: str | None = None, flat: bytes | None = None) -> bytes | None:
        """A program (text or flat) re-encoded as de Bruijn flat, or ``None`` if impossible.

        ``None`` means the program does not parse/decode, or holds a BLS12-381
        point, which has no flat encoding.
        """
        return self.convert_with_stderr(text=text, flat=flat)[0]

    def convert_with_stderr(
        self, *, text: str | None = None, flat: bytes | None = None
    ) -> tuple[bytes | None, str]:
        """:meth:`convert`, plus ``uplc``'s stderr (empty on success).

        The stderr tells a flat decode failure (``Flat deserialisation
        failure: ...``) from a free variable found while naming the program
        (``FreeIndex n``), which ``convert`` alone reports the same way.
        """
        if (flat is None) == (text is None):
            raise ValueError("give exactly one of flat or text")
        payload = {"flat_hex": flat.hex()} if flat is not None else {"text": text}
        r = self._http.post("/convert", json=payload)
        r.raise_for_status()
        body = r.json()
        if body["error_class"]:
            return None, body.get("stderr", "")
        return bytes.fromhex(body["flat_hex"]), ""

    def evaluate(
        self,
        *,
        flat: bytes | None = None,
        text: str | None = None,
        variant: str = "G",
        restricting: tuple[int, int] | None = None,
    ) -> OracleResult:
        """Evaluate a program (flat bytes or UPLC text) in counting or restricting mode."""
        if (flat is None) == (text is None):
            raise ValueError("give exactly one of flat or text")
        payload: dict = {"variant": variant}
        payload.update({"flat_hex": flat.hex()} if flat is not None else {"text": text})
        if restricting is not None:
            payload["restricting"] = {"cpu": restricting[0], "mem": restricting[1]}
        r = self._http.post("/evaluate", json=payload)
        r.raise_for_status()
        b = r.json()
        return OracleResult(
            error_class=b["error_class"],
            result_text=b["result_text"],
            result_flat=bytes.fromhex(b["result_flat_hex"]) if b["result_flat_hex"] else None,
            cpu=b["cpu"],
            mem=b["mem"],
            stderr=b["stderr"],
        )


def plutus_oracle_from_env() -> PlutusOracle | None:
    """A client for ``$VIBE_PLUTUS_ORACLE_URL``, or ``None`` when it is unset."""
    url = os.environ.get(ENV_VAR)
    return PlutusOracle(url) if url else None
