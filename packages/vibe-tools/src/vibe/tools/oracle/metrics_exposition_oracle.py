"""PrometheusSimple goldens from cardano-node 11.2.4: the ``Mem.resident`` exposition.

Starts the 11.2.4 release binary (any image with it under
``/opt/cardano-node/bin``: the oracle toolbox image,
``vibe.tools.oracle.toolbox.DEFAULT_IMAGE``) once per configuration in
:data:`CASES`, with no network and no peers, waits for a few resource periods
and scrapes its ``PrometheusSimple`` endpoint from inside the container (bash
``/dev/tcp``). It records, per case:

* whether anything listened on the case's port, and the HTTP status line and
  ``Content-Type`` of ``GET /metrics`` and of ``GET /health``;
* the exposition lines that name the resident-memory metric (``# TYPE``,
  ``# HELP`` and the sample line, the sample's value replaced by ``<n>``), and
  whether the body ends with ``# EOF``.

What it exercises, in cardano-node 11.2.4 (git rev ``20629111``): the
``PrometheusSimple`` backend chosen from the root namespace's options
(``Cardano/Node/Tracing/API.hs:174-198``), the resource tracer and its
frequency (``API.hs:107-109``, ``Tracers/Resources.hs:19-37``) and the metrics
prefix default (``Tracing/DefaultTraceConfig.hs:14``). The name rendering and
the backend string parse are trace-dispatcher's (2.13.4 in 11.2.4, from CHaP;
the last copy in the cardano-node tree, 2.11.1 at commit ``9d33717d``, is
``src/Cardano/Logging/Prometheus/Exposition.hs:32-98`` and
``src/Cardano/Logging/Types.hs``, ``parsePrometheusString``). The goldens are
what the binary did, so they stand whatever the library source says.

Usage (needs docker and the 11.2.4 image; nothing here runs in CI)::

    uv run python -m vibe.tools.oracle.metrics_exposition_oracle [--image IMAGE]

The golden goes to ``tests/conformance/vectors/node/resources/prometheus_simple.json``
and is read by ``packages/vibe-cardano/tests/node/test_resources.py``, which
builds every case's configuration with :func:`case_config` and renders vibe's
exposition from it.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "ABSENT",
    "CASES",
    "PORT_BASE",
    "REPO",
    "VECTORS",
    "Case",
    "case_config",
    "main",
    "record",
]

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/node/resources"
NODE = "/opt/cardano-node/bin/cardano-node"
DEFAULT_IMAGE = "vibe-node/haskell-oracle:11.2.4"
PORT_BASE = 12700
"""Case ``i`` serves (when it has a backend) on ``PORT_BASE + i``."""

_ENVELOPE = (REPO / "infra/preview-deploy/haskell-preview/config", "config.json")
_LEGACY = (
    REPO / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config",
    "config.json",
)
_NO_PEERS = {"bootstrapPeers": None, "localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}
_ABSENT: Any = object()
"""A key the case removes from the configuration (exported as ``ABSENT``)."""


@dataclass(frozen=True, slots=True)
class Case:
    """One configuration.

    ``dialect`` is ``envelope`` (the preview configuration, tracing settings
    under ``Configuration.HermodTracing``) or ``legacy`` (the flat
    configuration of cardano-node's config-compare test). ``backend`` is the
    ``PrometheusSimple`` backend string put in the namespace ``root_key``'s
    backends, ``{port}`` replaced by the case's port, or ``None`` for no such
    backend; ``extra_backend`` is one more root backend string. ``prefix`` and
    ``frequency`` set ``TraceOptionMetricsPrefix`` and
    ``TraceOptionResourceFrequency`` (``ABSENT`` removes the key, ``None``
    leaves the base's value). ``no_tracing`` removes the tracing settings
    altogether (``HermodTracing``, or the legacy ``TraceOptions``), and
    ``no_trace_options`` only its ``TraceOptions``. ``ns_backend`` adds
    ``(namespace, backend string)`` to another namespace's backends.
    ``scrape_port`` scrapes that port instead of the case's own: such cases run
    one at a time, after the others.

    ``edits`` are applied, in order, to the tracing object after all of the
    above: ``("move", a, b)`` renames key ``a`` to ``b``; ``("set", k, v)`` and
    ``("pop", k, None)`` set and remove a key; ``("copy", a, b)`` puts a deep
    copy of ``a``'s value under ``b``; ``("add_backend", k, s)`` appends the
    backend string ``s`` (``{port}`` replaced) to the root backends of the
    options under ``k``. They write trace-dispatcher 2.13's newer keys
    (``Options``, ``MetricsPrefix``, ...) that the legacy-key fields do not.
    """

    dialect: str = "envelope"
    backend: str | None = "PrometheusSimple suffix 127.0.0.1 {port}"
    root_key: str = ""
    extra_backend: str | None = None
    prefix: Any = None
    frequency: Any = None
    no_tracing: bool = False
    no_trace_options: bool = False
    ns_backend: tuple[str, str] | None = None
    scrape_port: int | None = None
    edits: tuple[tuple[str, str, Any], ...] = ()


ABSENT: Any = _ABSENT

_TO_OPTIONS = ("move", "TraceOptions", "Options")
_COPY_OPTIONS = ("copy", "TraceOptions", "Options")
_OPTIONS_BACKEND = ("add_backend", "Options", "PrometheusSimple suffix 127.0.0.1 {port}")

CASES: dict[str, Case] = {
    "envelope-suffix": Case(),
    "envelope-nosuffix": Case(backend="PrometheusSimple nosuffix 127.0.0.1 {port}"),
    "envelope-port-only": Case(backend="PrometheusSimple {port}"),
    "envelope-host-port": Case(backend="PrometheusSimple 127.0.0.1 {port}"),
    "envelope-custom-prefix": Case(prefix="vibe.test-prefix x+."),
    "envelope-no-prefix": Case(prefix=ABSENT),
    "envelope-frequency-0": Case(frequency=0),
    "envelope-no-frequency": Case(frequency=ABSENT),
    "envelope-no-backend": Case(backend=None),
    "envelope-unknown-backend": Case(extra_backend="Bogus"),
    "envelope-invalid-port": Case(backend="PrometheusSimple suffix 127.0.0.1 0"),
    "envelope-invalid-modifier": Case(backend="PrometheusSimple loud 127.0.0.1 {port}"),
    "envelope-ns-invalid-backend": Case(ns_backend=("ChainDB", "PrometheusSimple suffix 0")),
    "envelope-frequency-string": Case(frequency="1000"),
    "envelope-no-trace-options": Case(backend=None, no_trace_options=True, scrape_port=12798),
    "legacy-suffix": Case(dialect="legacy"),
    "legacy-nosuffix-no-prefix": Case(
        dialect="legacy", backend="PrometheusSimple nosuffix 127.0.0.1 {port}", prefix=ABSENT
    ),
    "legacy-cardano-root": Case(dialect="legacy", root_key="Cardano"),
    "legacy-invalid-port": Case(dialect="legacy", backend="PrometheusSimple 65536"),
    "envelope-no-tracing": Case(backend=None, no_tracing=True, scrape_port=12798),
    "legacy-no-trace-options": Case(
        dialect="legacy", backend=None, no_tracing=True, scrape_port=12798
    ),
    # trace-dispatcher 2.13's newer keys. 11.2.4 reads either the legacy set
    # (TraceOptions, TraceOptionMetricsPrefix, ...) or, when that fails, the
    # newer one (Options, MetricsPrefix, ...); never a mix of the two.
    "legacy-options": Case(
        dialect="legacy", prefix=ABSENT, edits=(_TO_OPTIONS, ("set", "MetricsPrefix", "vibe.new."))
    ),
    "envelope-options": Case(
        prefix=ABSENT, edits=(_TO_OPTIONS, ("set", "MetricsPrefix", "vibe.new."))
    ),
    "legacy-options-legacy-prefix": Case(
        dialect="legacy", prefix="vibe.old.", edits=(_TO_OPTIONS,)
    ),
    "envelope-options-legacy-prefix": Case(prefix="vibe.old.", edits=(_TO_OPTIONS,)),
    "legacy-trace-options-new-prefix": Case(
        dialect="legacy", prefix=ABSENT, edits=(("set", "MetricsPrefix", "vibe.new."),)
    ),
    "envelope-trace-options-new-prefix": Case(
        prefix=ABSENT, edits=(("set", "MetricsPrefix", "vibe.new."),)
    ),
    "legacy-options-legacy-frequency-0": Case(dialect="legacy", frequency=0, edits=(_TO_OPTIONS,)),
    "envelope-options-legacy-frequency-0": Case(frequency=0, edits=(_TO_OPTIONS,)),
    "legacy-options-resource-frequency-0": Case(
        dialect="legacy",
        frequency=ABSENT,
        edits=(_TO_OPTIONS, ("set", "ResourceFrequency", 0)),
    ),
    "legacy-both-trace-options-win": Case(
        dialect="legacy", backend=None, edits=(_COPY_OPTIONS, _OPTIONS_BACKEND)
    ),
    "envelope-both-trace-options-win": Case(backend=None, edits=(_COPY_OPTIONS, _OPTIONS_BACKEND)),
    "legacy-both-invalid-trace-options": Case(
        dialect="legacy",
        backend=None,
        edits=(
            _COPY_OPTIONS,
            _OPTIONS_BACKEND,
            ("add_backend", "TraceOptions", "PrometheusSimple 0"),
        ),
    ),
    "legacy-both-legacy-frequency-string": Case(
        dialect="legacy", backend=None, frequency="1000", edits=(_COPY_OPTIONS, _OPTIONS_BACKEND)
    ),
    "legacy-both-trace-options-not-object": Case(
        dialect="legacy",
        backend=None,
        edits=(_COPY_OPTIONS, _OPTIONS_BACKEND, ("set", "TraceOptions", 5)),
    ),
    "legacy-both-options-not-object": Case(dialect="legacy", edits=(("set", "Options", 5),)),
    "legacy-both-ledger-frequency-string": Case(
        dialect="legacy",
        backend=None,
        edits=(
            _COPY_OPTIONS,
            _OPTIONS_BACKEND,
            ("set", "TraceOptionLedgerMetricsFrequency", "x"),
        ),
    ),
    "legacy-options-invalid-port": Case(
        dialect="legacy", backend="PrometheusSimple 0", edits=(_TO_OPTIONS,)
    ),
    "legacy-options-not-object": Case(
        dialect="legacy",
        backend=None,
        edits=(("pop", "TraceOptions", None), ("set", "Options", 5)),
    ),
    "legacy-options-prefix-not-text": Case(
        dialect="legacy", edits=(_TO_OPTIONS, ("set", "MetricsPrefix", 5))
    ),
    "legacy-trace-options-new-prefix-not-text": Case(
        dialect="legacy", edits=(("set", "MetricsPrefix", 5),)
    ),
    "legacy-options-forwarder-string": Case(
        dialect="legacy", edits=(_TO_OPTIONS, ("set", "Forwarder", "x"))
    ),
    "legacy-options-prometheus-run-object": Case(
        dialect="legacy", edits=(_TO_OPTIONS, ("set", "PrometheusSimpleRun", {}))
    ),
    "legacy-options-prometheus-run-null": Case(
        dialect="legacy", edits=(_TO_OPTIONS, ("set", "PrometheusSimpleRun", None))
    ),
    "legacy-options-prometheus-run-bool": Case(
        dialect="legacy", edits=(_TO_OPTIONS, ("set", "PrometheusSimpleRun", True))
    ),
    "legacy-forwarder-string": Case(
        dialect="legacy", edits=(("set", "TraceOptionForwarder", "x"),)
    ),
    "legacy-prometheus-run-string": Case(
        dialect="legacy", edits=(("set", "TracePrometheusSimpleRun", "x"),)
    ),
    "legacy-ledger-frequency-string": Case(
        dialect="legacy", edits=(("set", "TraceOptionLedgerMetricsFrequency", "x"),)
    ),
    "legacy-node-name-number": Case(dialect="legacy", edits=(("set", "TraceOptionNodeName", 5),)),
}
"""Every case, by name; case ``i`` (in this order) uses port ``PORT_BASE + i``."""


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def _tracing(cfg: dict[str, Any]) -> dict[str, Any]:
    if "Configuration" in cfg:
        return cfg["Configuration"].setdefault("HermodTracing", {})
    return cfg


def case_config(case: Case, port: int) -> dict[str, Any]:
    """The case's configuration file content (genesis paths relative to it, as in its base)."""
    src, name = _ENVELOPE if case.dialect == "envelope" else _LEGACY
    cfg = _load(src / name)
    if "Configuration" in cfg:
        cfg["Configuration"].setdefault("Consensus", {})["ConsensusMode"] = "PraosMode"
    if case.no_tracing:
        if "Configuration" in cfg:
            cfg["Configuration"].pop("HermodTracing", None)
        else:
            cfg.pop("TraceOptions", None)
        return cfg
    tracing = _tracing(cfg)
    if case.no_trace_options:
        tracing.pop("TraceOptions", None)
        return cfg
    options = tracing.setdefault("TraceOptions", {})
    root = options.setdefault("", {"severity": "Notice"})
    backends = [b for b in root.get("backends", []) if not b.startswith("PrometheusSimple")]
    if case.extra_backend is not None:
        backends.append(case.extra_backend)
    root["backends"] = backends
    if case.backend is not None:
        target = options.setdefault(case.root_key, {}) if case.root_key else root
        target["backends"] = [*target.get("backends", []), case.backend.format(port=port)]
    if case.ns_backend is not None:
        ns, backend = case.ns_backend
        options.setdefault(ns, {})["backends"] = [backend]
    for key, value in (
        ("TraceOptionMetricsPrefix", case.prefix),
        ("TraceOptionResourceFrequency", case.frequency),
    ):
        if value is ABSENT:
            tracing.pop(key, None)
        elif value is not None:
            tracing[key] = value
    for op, key, arg in case.edits:
        if op == "move":
            tracing[arg] = tracing.pop(key)
        elif op == "set":
            tracing[key] = copy.deepcopy(arg)
        elif op == "pop":
            tracing.pop(key, None)
        elif op == "copy":
            tracing[arg] = copy.deepcopy(tracing[key])
        elif op == "add_backend":
            tracing[key][""]["backends"].append(arg.format(port=port))
        else:
            raise ValueError(f"unknown edit {op!r}")
    return cfg


def _job(name: str, port: int, wait_s: int) -> str:
    """One case: start the node, wait, scrape ``/metrics`` and ``/health``, stop it.

    ``<name>.node`` gets ``running`` when the node was still up at the scrape,
    else its exit status.
    """
    get = (
        "exec 3<>/dev/tcp/127.0.0.1/{port} || exit 7; "
        "printf 'GET {path} HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\nConnection: close\\r\\n\\r\\n' >&3; "
        "timeout 3 cat <&3; exit 0"
    )
    return (
        f"cd /cases/{name} && "
        f"( {NODE} run --config config.json --topology topology.json "
        f"--database-path /tmp/db-{name} --socket-path /tmp/s-{name} "
        f"--host-addr 127.0.0.1 --port {port + 1000} > /out/{name}.log 2>&1 & "
        f"pid=$!; sleep {wait_s}; "
        f'bash -c "{get.format(port=port, path="/metrics")}" > /out/{name}.metrics '
        f"2> /out/{name}.err; echo $? > /out/{name}.rc; "
        f'bash -c "{get.format(port=port, path="/health")}" > /out/{name}.health 2>/dev/null; '
        f"if kill -0 $pid 2>/dev/null; then echo running > /out/{name}.node; kill $pid; wait $pid; "
        f"else wait $pid; echo $? > /out/{name}.node; fi )"
    )


def _parse(raw: bytes) -> dict[str, Any]:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", errors="replace").split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    # The server may answer what follows the request too (the scrape sends no
    # more, but a lingering read can see an empty request): keep one response.
    length = int(headers["content-length"])
    if len(body) < length:
        raise RuntimeError(f"short read: {len(body)} of {length} bytes")
    body = body[:length]
    return {
        "status": lines[0],
        "content_type": headers.get("content-type"),
        "body": body.decode("utf-8", errors="replace"),
    }


def _resident_lines(body: str) -> list[str]:
    out: list[str] = []
    for line in body.split("\n"):
        if "Mem_resident" not in line:
            continue
        if not line.startswith("#"):
            name, _, value = line.rpartition(" ")
            assert value.isdigit(), line
            line = f"{name} <n>"
        out.append(line)
    return out


def _run(image: str, root: Path, jobs_file: str, jobs: int) -> None:
    script = f"tr '\\n' '\\0' < /{jobs_file} | xargs -0 -P {jobs} -I CMD bash -c CMD; true"
    subprocess.run(
        ["docker", "run", "--rm", "--network", "none",
         "-v", f"{root / 'cases'}:/cases:ro", "-v", f"{root / 'out'}:/out",
         "-v", f"{root / jobs_file}:/{jobs_file}:ro",
         "--tmpfs", "/tmp", "--entrypoint", "bash", image, "-c", script],
        check=True,
    )  # fmt: skip


def record(image: str, wait_s: int, jobs: int, raw_dir: Path | None = None) -> dict[str, Any]:
    """Run every case; ``{name: {"node", "listening", ...}}``."""
    from vibe.tools.oracle.genesis_oracle import extract_error_lines

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cases_dir, out_dir = root / "cases", root / "out"
        cases_dir.mkdir()
        out_dir.mkdir()
        out_dir.chmod(0o777)
        parallel: list[str] = []
        serial: list[str] = []
        for i, (name, case) in enumerate(CASES.items()):
            src, _ = _ENVELOPE if case.dialect == "envelope" else _LEGACY
            d = cases_dir / name
            shutil.copytree(src, d, ignore=shutil.ignore_patterns("*.log", "db", "topology*.json"))
            (d / "config.json").write_text(json.dumps(case_config(case, PORT_BASE + i), indent=2))
            (d / "topology.json").write_text(json.dumps(_NO_PEERS))
            if case.scrape_port is None:
                parallel.append(_job(name, PORT_BASE + i, wait_s))
            else:
                serial.append(_job(name, case.scrape_port, wait_s))
        (root / "parallel.txt").write_text("\n".join(parallel) + "\n")
        (root / "serial.txt").write_text("\n".join(serial) + "\n")
        _run(image, root, "parallel.txt", jobs)
        _run(image, root, "serial.txt", 1)
        if raw_dir is not None:
            shutil.copytree(out_dir, raw_dir, dirs_exist_ok=True)
        result: dict[str, Any] = {}
        for name in CASES:
            node = (out_dir / f"{name}.node").read_text().strip()
            raw = (out_dir / f"{name}.metrics").read_bytes()
            listening = int((out_dir / f"{name}.rc").read_text()) == 0 and bool(raw)
            entry: dict[str, Any] = {
                "node": node if node == "running" else int(node),
                "listening": listening,
            }
            if listening:
                m = _parse(raw)
                h = _parse((out_dir / f"{name}.health").read_bytes())
                entry |= {
                    "metrics": {"status": m["status"], "content_type": m["content_type"]},
                    "health": {"status": h["status"], "content_type": h["content_type"]},
                    "resident": _resident_lines(m["body"]),
                    "eof": m["body"].endswith("# EOF\n"),
                }
            if node != "running":
                log = (out_dir / f"{name}.log").read_text(errors="replace")
                entry["lines"] = extract_error_lines(log, f"/cases/{name}")
            result[name] = entry
        return result


def _image_id(image: str) -> str:
    proc = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return proc.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="metrics_exposition_oracle", description=__doc__.split("\n")[0]
    )
    p.add_argument("--image", default=os.environ.get("VIBE_ORACLE_IMAGE") or DEFAULT_IMAGE)
    p.add_argument("--wait", type=int, default=8, help="seconds between start and scrape")
    p.add_argument("--jobs", type=int, default=4, help="nodes started at once")
    p.add_argument("--raw-dir", type=Path, help="also keep the raw responses and logs here")
    args = p.parse_args(argv)
    cases = record(args.image, args.wait, args.jobs, args.raw_dir)
    VECTORS.mkdir(parents=True, exist_ok=True)
    meta = {
        "producer": "vibe.tools.oracle.metrics_exposition_oracle",
        "cardano_node": "11.2.4 (git rev 206291115de9cc2c6661827e60748468062f421b)",
        "image": args.image,
        "image_id": _image_id(args.image),
        "port_base": PORT_BASE,
        "base_configs": {
            "envelope": "infra/preview-deploy/haskell-preview/config/config.json",
            "legacy": "vendor/cardano-node/cardano-node/test/cardano-config-compare/config/"
            "config.json",
        },
    }
    out = VECTORS / "prometheus_simple.json"
    out.write_text(json.dumps({"meta": meta, "cases": cases}, indent=1) + "\n")
    print(f"wrote {out.relative_to(REPO)} ({len(cases)} cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
