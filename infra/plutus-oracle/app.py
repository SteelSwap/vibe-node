"""HTTP wrapper around the plutus 1.71.0.0 ``uplc`` executable (the Plutus oracle sidecar).

Haskell counterpart: ``plutus-executables`` ``uplc`` at tag 1.71.0.0
(``vendor/plutus/plutus-executables/executables/uplc/Main.hs``), the same CEK
machine, cost models and builtin semantics variants the 11.2.4 node links.
``uplc evaluate`` uses ``defaultCekParametersForVariant`` and
``defaultCaserBuiltinFor newestPV`` (Main.hs:819-826 via
``standaloneCaserBuiltin``, plutus-ledger-api/executables/src/PlutusCore/Executable/Eval.hs:39-40),
which is what the
plutus-conformance suite uses (``plutus-conformance/src/PlutusConformance/CekEvaluator.hs``),
so the corpus's ``.budget.expected`` values are reproduced under variant G
(whose costs are model E, ``ExBudgetingDefaults.cekCostModelForVariant``).

Endpoints:

``GET /health``
    ``{"status": "ok", "uplc": "<uplc --version>"}``.

``GET /model/<variant>``
    ``uplc dump-cost-model -S <variant>``: the default cost-model parameters
    of a builtin semantics variant (``A`` … ``G``), as JSON.

``POST /convert`` ``{"text": "<uplc program>"}`` or ``{"flat_hex": "..."}``
    The program re-encoded as de Bruijn flat (``uplc convert --of flat``).
    Flat drops names, so two programs are alpha-equivalent exactly when their
    flat encodings are equal; this is how results are compared with the
    corpus's ``.expected`` files. Programs holding BLS12-381 points have no
    flat encoding (``error_class: "unencodable"``).

``POST /evaluate`` ``{"flat_hex" | "text", "variant": "G", "restricting": {"cpu", "mem"}?}``
    Evaluates the program with ``uplc evaluate`` in counting mode (or
    restricting mode with the given budget) and returns::

        {"error_class": null | "decode" | "evaluation",
         "result_text": "...", "result_flat_hex": "..." | null,
         "cpu": 123, "mem": 45, "stderr": "..."}

    ``decode`` covers parse and flat-decode failures and free variables (the
    conformance runner's ``DecodeError``); ``evaluation`` is a CEK failure,
    including running out of budget. ``result_flat_hex`` is the flat encoding
    of ``(program <version> <result>)``, or null when the result has no flat
    encoding.

The sidecar is a verification tool: it runs on a developer machine or the
devnet host, never in CI (rework plan §2.1).
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

from flask import Flask, jsonify, request

UPLC = os.environ.get("UPLC_BIN", "/usr/local/bin/uplc")
TIMEOUT_S = float(os.environ.get("UPLC_TIMEOUT_S", "120"))
VARIANTS = frozenset("ABCDEFG")
_VERSION_RE = re.compile(r"\(\s*program\s+(\d+\.\d+\.\d+)")
_BUDGET_RE = re.compile(r"^(CPU budget|Memory budget):\s+(-?\d+)\s*$")

app = Flask(__name__)


class SidecarError(Exception):
    """A request the sidecar cannot serve (bad input), reported as HTTP 400."""


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [UPLC, *args], capture_output=True, text=True, timeout=TIMEOUT_S, check=False
    )


def _flat_version(flat: bytes) -> str:
    """The program version from a flat-encoded program.

    A flat ``Program`` starts with three ``Natural``s, each a little-endian
    sequence of 7-bit groups with a continuation bit. At offset 0 they are
    byte aligned.
    """
    parts: list[int] = []
    pos = 0
    for _ in range(3):
        value, shift = 0, 0
        while True:
            byte = flat[pos]
            pos += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                break
        parts.append(value)
    return ".".join(map(str, parts))


def _to_flat(tmp: Path, src: Path, fmt: str) -> tuple[bytes | None, str]:
    out = tmp / f"{src.stem}.converted.flat"
    proc = _run("convert", "-i", str(src), "--if", fmt, "-o", str(out), "--of", "flat")
    if proc.returncode != 0 or not out.exists():
        return None, proc.stderr
    return out.read_bytes(), proc.stderr


def _program_version(src: Path, fmt: str) -> str | None:
    """The input program's version (``1.0.0`` or ``1.1.0``)."""
    if fmt == "flat":
        return _flat_version(src.read_bytes())
    m = _VERSION_RE.match(_strip_leading_comments(src.read_text()))
    return m.group(1) if m else None


def _strip_leading_comments(text: str) -> str:
    """Drop leading whitespace, ``--`` line comments and nested ``{- -}`` block comments."""
    while True:
        text = text.lstrip()
        if text.startswith("--"):
            text = text.partition("\n")[2]
        elif text.startswith("{-"):
            depth, i = 0, 0
            while i < len(text):
                if text.startswith("{-", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("-}", i):
                    depth, i = depth - 1, i + 2
                    if depth == 0:
                        break
                else:
                    i += 1
            text = text[i:]
        else:
            return text


def _program_input(tmp: Path, body: dict) -> tuple[Path, str]:
    if "flat_hex" in body:
        try:
            raw = bytes.fromhex(body["flat_hex"])
        except (TypeError, ValueError) as exc:
            raise SidecarError(f"flat_hex is not hex: {exc}") from None
        path = tmp / "prog.flat"
        path.write_bytes(raw)
        return path, "flat"
    if "text" in body:
        path = tmp / "prog.uplc"
        path.write_text(body["text"])
        return path, "textual"
    raise SidecarError("give flat_hex or text")


@app.get("/health")
def health():
    """Liveness plus the uplc version string."""
    proc = _run("--version")
    return jsonify({"status": "ok", "uplc": (proc.stdout or proc.stderr).strip()})


@app.get("/model/<variant>")
def model(variant: str):
    """``uplc dump-cost-model -S <variant>``."""
    if variant not in VARIANTS:
        return jsonify({"error": f"variant must be one of {sorted(VARIANTS)}"}), 400
    proc = _run("dump-cost-model", "-S", variant)
    if proc.returncode != 0:
        return jsonify({"error": proc.stderr}), 500
    return app.response_class(proc.stdout, mimetype="application/json")


@app.post("/convert")
def convert():
    """Textual program → de Bruijn flat, for alpha-equivalence by byte comparison."""
    body = request.get_json(force=True)
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        try:
            src, fmt = _program_input(tmp, body)
        except SidecarError as exc:
            return jsonify({"error": str(exc)}), 400
        flat, stderr = _to_flat(tmp, src, fmt)
    if flat is None:
        unencodable = "Flat encoding is not supported" in stderr
        return jsonify(
            {"error_class": "unencodable" if unencodable else "decode", "stderr": stderr}
        )
    return jsonify({"error_class": None, "flat_hex": flat.hex()})


@app.post("/evaluate")
def evaluate():
    """Decode, evaluate with the CEK machine, report result and budget."""
    body = request.get_json(force=True)
    variant = body.get("variant", "G")
    if variant not in VARIANTS:
        return jsonify({"error": f"variant must be one of {sorted(VARIANTS)}"}), 400
    if "cost_params" in body:
        # uplc 1.71 has no flag to override cost-model parameters; it always
        # uses the variant's default model. Refuse rather than ignore.
        return jsonify({"error": "cost_params is not supported by uplc 1.71"}), 400
    budget_args = ["--counting"]
    if (r := body.get("restricting")) is not None:
        budget_args = ["--restricting", f"{int(r['cpu'])}:{int(r['mem'])}"]

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        try:
            src, fmt = _program_input(tmp, body)
        except SidecarError as exc:
            return jsonify({"error": str(exc)}), 400
        proc = _run("evaluate", "-i", str(src), "--if", fmt, "-S", variant, *budget_args)
        out = {
            "error_class": None,
            "result_text": None,
            "result_flat_hex": None,
            "cpu": None,
            "mem": None,
            "stderr": proc.stderr,
        }
        result_lines = []
        for line in proc.stdout.splitlines():
            m = _BUDGET_RE.match(line)
            if m:
                out["cpu" if m.group(1) == "CPU budget" else "mem"] = int(m.group(2))
            else:
                result_lines.append(line)
        if proc.returncode != 0:
            # With --counting/--restricting, uplc prints the budget after every
            # evaluation, failed or not (Main.hs:838-848). No budget means the
            # program never reached the machine: it failed to parse or decode,
            # or (textual input) it has a free variable, which the conformance
            # runner also reports as a decode error (CekEvaluator.hs).
            out["error_class"] = "evaluation" if out["cpu"] is not None else "decode"
            return jsonify(out)
        result_text = "\n".join(result_lines).strip()
        out["result_text"] = result_text
        # Re-encode (program <version> <result>) as de Bruijn flat so callers
        # can compare results up to alpha-equivalence. The version comes from
        # the input; results holding BLS12-381 points have no flat encoding,
        # in which case only result_text is returned.
        version = _program_version(src, fmt)
        if version is not None:
            wrapped = tmp / "result.uplc"
            wrapped.write_text(f"(program {version} {result_text})")
            result_flat, _ = _to_flat(tmp, wrapped, "textual")
            if result_flat is not None:
                out["result_flat_hex"] = result_flat.hex()
        return jsonify(out)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8090")), threaded=True)
