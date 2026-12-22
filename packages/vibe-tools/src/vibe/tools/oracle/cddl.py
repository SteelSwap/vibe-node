"""Client for the CDDL sidecar (``infra/cddl``): the CDDL tools the Haskell suites call.

Implements the ``CddlValidator`` contract (:mod:`vibe.tools.oracle.types`,
module m7.0.2) for module m7.0.5. The sidecar runs the same programs, at the
same versions, as Haskell's own CDDL checks (paths under ``vendor/``):

* network specs (``network/*``): Ruby ``cddl`` 0.12.9 validate/generate on
  ``cddlc``-resolved specs, plus ``diag2cbor.rb`` (cbor-diag 0.10.2), as
  cardano-diffusion's ``protocols-cddl`` suite does
  (ouroboros-network/cardano-diffusion/protocols/cddl/Main.hs:265-311,405-419,790-806);
* consensus and ledger specs (``consensus/*``, ``ledger/*``): ``cuddle``
  1.8.0.0 ``validate-cbor``, as ``Test.Util.Serialisation.CDDL.cddlTest``
  does (ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/CDDL.hs:46-64),
  on the specs ``GenCDDLs.withCDDLs`` builds
  (ouroboros-consensus/ouroboros-consensus-cardano/test/cardano-test/Test/Consensus/Cardano/GenCDDLs.hs:37-96).

The sidecar never runs in CI. Tests that need it carry the ``oracle`` marker
and call :func:`cddl_oracle_from_env`, which returns ``None`` when
``VIBE_CDDL_ORACLE_URL`` is unset; such a test skips, and
``--require-oracles`` turns the skip into a failure on hosts meant to run it.
Start the sidecar with ``docker compose -f infra/cddl/compose.yml up -d --build``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

__all__ = [
    "ENV_VAR",
    "EXPECTED_TOOLS",
    "CddlOracle",
    "CddlOracleError",
    "Generated",
    "Validation",
    "cddl_oracle_from_env",
    "default_validator",
]

ENV_VAR = "VIBE_CDDL_ORACLE_URL"

#: Gem and tool versions the sidecar must report (infra/cddl/Dockerfile).
EXPECTED_TOOLS = {
    "cddl": "cddl-0.12.9",
    "cbor-diag": "cbor-diag-0.10.2",
    "cddlc": "cddlc-0.4.2",
    "cuddle": "1.8.0.0",
    "ruby": "ruby 3.3.10",
}


class CddlOracleError(RuntimeError):
    """The sidecar refused a request or failed to run a tool."""


@dataclass(frozen=True, slots=True)
class Validation:
    """One ``/validate`` answer.

    ``verdict`` is ``valid``, ``invalid`` (the schema check failed) or
    ``malformed`` (not one well-formed CBOR item). A check the tool could not
    run (unknown rule, unparsable spec) is not a verdict: :meth:`CddlOracle.check`
    raises :class:`CddlOracleError` for it.
    """

    valid: bool
    verdict: str
    tool: str
    spec: str
    rule: str | None
    stdout: str
    stderr: str

    @property
    def message(self) -> str:
        """The tool's diagnostic, for assertion messages (Ruby ``cddl``'s
        ``*** Unused rule`` warnings dropped).
        """
        text = "\n".join(part for part in (self.stderr, self.stdout) if part)
        lines = [ln for ln in text.splitlines() if not ln.startswith("*** Unused rule")]
        return "\n".join(lines).strip()


@dataclass(frozen=True, slots=True)
class Generated:
    """One generated instance: the diagnostic notation line and its CBOR."""

    diag: str
    cbor: bytes


class CddlOracle:
    """Thin HTTP client for the sidecar; satisfies :class:`~vibe.tools.oracle.types.CddlValidator`."""

    def __init__(self, base_url: str, *, timeout: float = 600.0) -> None:
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout)

    def close(self) -> None:
        """Close the HTTP connection pool."""
        self._http.close()

    def __enter__(self) -> CddlOracle:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _post(self, path: str, body: dict) -> dict:
        resp = self._http.post(path, json=body)
        data = resp.json()
        if resp.status_code != 200:
            raise CddlOracleError(f"{path} HTTP {resp.status_code}: {data.get('error', data)}")
        return data

    def health(self) -> dict:
        """``GET /health``: status and tool versions."""
        resp = self._http.get("/health")
        resp.raise_for_status()
        return resp.json()

    def check_tools(self) -> None:
        """Raise unless the sidecar reports the pinned tool versions and a mounted vendor/."""
        h = self.health()
        tools = h.get("tools", {})
        gems = tools.get("gems", {})
        wrong = []
        for name, want in EXPECTED_TOOLS.items():
            have = gems.get(name, []) if name in gems else tools.get(name, "")
            if want not in have:
                wrong.append(f"{name}: want {want}, have {have}")
        if wrong or not h.get("vendor_ok"):
            why = wrong or "vendor/ not mounted"
            raise CddlOracleError(f"sidecar tools/vendor mismatch: {why}")

    def specs(self) -> dict[str, dict]:
        """``GET /specs``: spec id → {tool, rule, path, ...}."""
        resp = self._http.get("/specs")
        resp.raise_for_status()
        return resp.json()

    def spec_text(self, spec: str) -> str:
        """The resolved spec text the tool reads."""
        resp = self._http.get(f"/spec/{spec}")
        resp.raise_for_status()
        return resp.json()["text"]

    def check(
        self,
        spec: str,
        cbor: bytes,
        rule: str | None = None,
        overrides: dict[str, str] | None = None,
    ) -> Validation:
        """Validate ``cbor`` against ``rule`` (default: the spec's) and return the full answer.

        ``overrides`` replaces whole rule definitions before validation (for
        instance the network specs' ``point = any`` with the Cardano point).
        """
        body: dict = {"spec": spec, "cbor_hex": cbor.hex()}
        if rule is not None:
            body["rule"] = rule
        if overrides:
            body["overrides"] = overrides
        d = self._post("/validate", body)
        return Validation(
            d["valid"], d["verdict"], d["tool"], d["spec"], d["rule"], d["stdout"], d["stderr"]
        )

    def validate(self, spec: str, rule: str, cbor: bytes) -> tuple[bool, str]:
        """``CddlValidator.validate``: (ok, message); raises if the check could not run."""
        v = self.check(spec, cbor, rule or None)
        return v.valid, v.message

    def generate_instances(
        self,
        spec: str,
        rule: str | None,
        n: int,
        seed: int,
        overrides: dict[str, str] | None = None,
    ) -> list[Generated]:
        """``n`` seeded instances from Ruby ``cddl generate`` (diag line and CBOR)."""
        body: dict = {"spec": spec, "n": n, "seed": seed}
        if rule is not None:
            body["rule"] = rule
        if overrides:
            body["overrides"] = overrides
        d = self._post("/generate", body)
        if d.get("error"):
            raise CddlOracleError(f"generate {spec}: {d['error']}")
        return [Generated(i["diag"], bytes.fromhex(i["cbor_hex"])) for i in d["instances"]]

    def generate(self, spec: str, rule: str, n: int, seed: int) -> Sequence[bytes]:
        """``CddlValidator.generate``: the CBOR of ``n`` seeded instances."""
        return [g.cbor for g in self.generate_instances(spec, rule or None, n, seed)]

    def peer_sharing_vectors(self) -> list[dict]:
        """MsgSharePeers encoded at image build time by Haskell's ``encodeRemoteAddress``."""
        resp = self._http.get("/vectors/peer-sharing")
        resp.raise_for_status()
        return resp.json()["vectors"]


def cddl_oracle_from_env() -> CddlOracle | None:
    """A client for ``$VIBE_CDDL_ORACLE_URL``, or ``None`` when it is unset."""
    url = os.environ.get(ENV_VAR)
    return CddlOracle(url) if url else None


def default_validator() -> CddlOracle | None:
    """The :class:`~vibe.tools.oracle.types.CddlValidator` the unit suites use.

    ``None`` when ``VIBE_CDDL_ORACLE_URL`` is unset, so the caller skips.
    Specs may be catalogue ids (``network/chain-sync``) or repository paths
    (``vendor/ouroboros-network/.../chain-sync.cddl``).
    """
    return cddl_oracle_from_env()
