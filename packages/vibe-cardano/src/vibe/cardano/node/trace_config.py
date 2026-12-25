"""The node's tracing configuration, the part the metrics need (trace-dispatcher ``TraceConfig``).

cardano-node 11.2.4 reads its tracing settings (``TraceOptions`` and the
``TraceOption*`` keys) in ``initTraceDispatcher``, after the protocol is
instantiated and before the node opens its database (cardano-node
``cardano-node/src/Cardano/Node/Run.hs:248-257``, ``Tracing/API.hs:85-109``).
Three settings reach what vibe-node runs:

* the root namespace's ``PrometheusSimple [suffix|nosuffix] [host] port``
  backend, which starts the metrics endpoint (``API.hs:174-198``: only the
  namespace ``[]`` is looked at, and the first such backend is used);
* ``TraceOptionMetricsPrefix``, prepended to every metric name (trace-dispatcher
  ``Tracer/EKG.hs:37,62``);
* ``TraceOptionResourceFrequency``, the resource tracer's delay in ms
  (``API.hs:107-109``: ``fromMaybe 1000``).

Haskell sources. The node at the cardano-node pin ``20629111``:
``Run.hs``, ``Tracing/API.hs``, ``Tracing/DefaultTraceConfig.hs:12-14``
(``defaultCardanoConfig``, the prefix ``cardano.node.metrics.``) and
``Configuration/CardanoConfigResolve.hs:149-163,196-214`` (an envelope's
tracing settings are its ``Configuration.HermodTracing`` object, resolved by
cardano-config). trace-dispatcher is 2.13.4 in 11.2.4 (``^>= 2.13.0`` in
cardano-node.cabal:182; the freeze in infra/ledger-oracle), from CHaP, and is not
vendored; the last copy in the cardano-node tree is 2.11.1, at commit
``9d33717d`` (``git show 9d33717d:trace-dispatcher/<path>``):
``src/Cardano/Logging/ConfigurationParser.hs:30-153``
(``ConfigRepresentation``, ``readConfigurationWithDefault``,
``parseRepresentation``) and ``src/Cardano/Logging/Types.hs:391-423``
(``BackendConfig``'s ``FromJSON``, ``parsePrometheusString``).

Where 11.2.4's behaviour differs from that 2.11.1 source, the behaviour wins;
``tests/conformance/vectors/node/resources/prometheus_simple.json``
(``vibe.tools.oracle.metrics_exposition_oracle``) records it:

* the root namespace is the key ``""`` only: a ``PrometheusSimple`` backend
  under ``"Cardano"`` starts nothing (2.11.1 strips a leading ``Cardano``);
* an envelope's missing ``TraceOptionMetricsPrefix`` means no prefix (the
  legacy dialect's means ``cardano.node.metrics.``, ``defaultCardanoConfig``);
* an envelope with no ``HermodTracing`` runs with no endpoint; one whose
  ``HermodTracing`` has no ``TraceOptions`` is refused, as is a legacy file
  with no ``TraceOptions``;
* an invalid ``PrometheusSimple`` string in any namespace, an unknown backend
  string, or a ``TraceOptionResourceFrequency`` that is not a number, refuse
  the configuration;
* trace-dispatcher 2.13 reads two formats of the same settings, in both
  dialects: the legacy keys (``TraceOptions``, ``TraceOptionMetricsPrefix``,
  ``TraceOptionResourceFrequency``, ``TraceOptionLedgerMetricsFrequency``,
  ``TraceOptionNodeName``, ``TraceOptionForwarder``,
  ``TracePrometheusSimpleRun``) and, only when the legacy-key parse fails, the
  newer keys it renders (``Options``, ``MetricsPrefix``, ``Forwarder``,
  ``PrometheusSimpleRun``; cardano-testnet ``Testnet/Defaults.hs:368-377``).
  The two never mix: with ``Options`` the ``TraceOption*`` keys are not read,
  and no newer key sets the resource frequency, so it is the default; with a
  ``TraceOptions`` that parses, ``Options`` is not looked at. When both fail,
  the newer parse's error is reported (``key "Options" not found``).

Not ported (gap entry "Observability — tracing", docs/specs/gap-analysis.md):
severities, detail levels, frequency limiters and the other backends.
vibe-node does not refuse an unknown backend string, because trace-dispatcher
2.13's list of backends is not vendored. Of the forwarder and
``PrometheusSimpleRun`` settings, only their being objects is checked, not
their fields.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

__all__ = [
    "DEFAULT_METRICS_PREFIX",
    "NO_TRACE_CONFIG",
    "PrometheusSimple",
    "TraceConfig",
    "TraceConfigError",
    "parse_prometheus_string",
    "read_trace_config",
    "trace_config_from_value",
]

DEFAULT_METRICS_PREFIX = "cardano.node.metrics."
"""``tcMetricsPrefix`` of ``defaultCardanoConfig`` (DefaultTraceConfig.hs:14)."""

_INT64 = (-(2**63), 2**63 - 1)
_DECIMAL = re.compile(r"[0-9]+")  # Data.Text.Read.decimal: one or more ASCII digits


class TraceConfigError(ValueError):
    """The tracing settings do not parse: cardano-node 11.2.4 refuses to start."""


@dataclass(frozen=True, slots=True)
class PrometheusSimple:
    """``PrometheusSimple Bool (Maybe HostName) PortNumber`` (Types.hs:396).

    ``no_suffix`` drops the ``_int``/``_counter``/``_real`` name suffixes;
    ``host`` ``None`` binds ``127.0.0.1`` (``mkTCPServerRunner``,
    Prometheus/NetworkRun.hs:73).
    """

    no_suffix: bool
    host: str | None
    port: int


@dataclass(frozen=True, slots=True)
class TraceConfig:
    """The ``TraceConfig`` fields vibe-node uses (trace-dispatcher Types.hs ``TraceConfig``).

    ``prometheus_simple`` is the root namespace's first ``PrometheusSimple``
    backend (API.hs:189-195); ``metrics_prefix`` is ``tcMetricsPrefix`` and
    ``resource_frequency`` ``tcResourceFrequency``, ``None`` when unset.
    """

    prometheus_simple: PrometheusSimple | None = None
    metrics_prefix: str | None = None
    resource_frequency: int | None = None


NO_TRACE_CONFIG = TraceConfig()
"""No tracing settings: no endpoint, no prefix, the default resource frequency."""


def _parse_port(p: str) -> int:
    """``parsePort`` (Types.hs:419-423): a ``Word`` decimal, nothing after it, in 1..65535.

    ``T.decimal`` at ``Word`` accumulates modulo 2^64, so an overlong number
    wraps before the range check, as in Haskell.
    """
    m = _DECIMAL.match(p)
    port = int(m.group()) % 2**64 if m is not None else 0
    if m is None or m.end() != len(p) or not 0 < port < 65536:
        raise TraceConfigError(f"invalid PrometheusSimple port: {p!r}")
    return port


def parse_prometheus_string(t: str) -> PrometheusSimple:
    """``parsePrometheusString`` (Types.hs:405-423), on the string's words (``T.words``).

    Two words are ``PrometheusSimple port``; three are ``PrometheusSimple
    (suffix|nosuffix) port`` or, when the middle word is neither,
    ``PrometheusSimple host port``; four are ``PrometheusSimple
    (suffix|nosuffix) host port``.
    """
    words = t.split()
    valid_suffix = ("suffix", "nosuffix")
    match words:
        case ["PrometheusSimple", port]:
            return PrometheusSimple(False, None, _parse_port(port))
        case ["PrometheusSimple", arg, port]:
            p = _parse_port(port)
            if arg in valid_suffix:
                return PrometheusSimple(arg == "nosuffix", None, p)
            return PrometheusSimple(False, arg, p)
        case ["PrometheusSimple", no_suff, host, port]:
            if no_suff not in valid_suffix:
                raise TraceConfigError(f"invalid modifier for PrometheusSimple: {no_suff!r}")
            return PrometheusSimple(no_suff == "nosuffix", host, _parse_port(port))
    raise TraceConfigError(f"unknown backend: {t!r}")


def _backend(value: Any) -> PrometheusSimple | None:
    """``BackendConfig``'s ``parseJSON`` (Types.hs:395-403), the PrometheusSimple case.

    A backend must be a string. One whose first word is ``PrometheusSimple``
    is parsed by :func:`parse_prometheus_string`; any other is not looked at
    (11.2.4 refuses an unknown one: module docstring).
    """
    if not isinstance(value, str):
        raise TraceConfigError("parsing BackendConfig failed, expected String")
    words = value.split()
    if words[:1] == ["PrometheusSimple"]:
        return parse_prometheus_string(value)
    return None


def _maybe_int(obj: dict[str, Any], key: str) -> int | None:
    """``obj .:? key`` at ``Maybe Int``: absent or null is Nothing; else a bounded integral number."""
    v = obj.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise TraceConfigError(f"{key}: parsing Int failed, expected Number")
    if isinstance(v, float):
        if not v.is_integer():
            raise TraceConfigError(f"{key}: parsing Int failed, unexpected floating number {v}")
        v = int(v)
    if not _INT64[0] <= v <= _INT64[1]:
        raise TraceConfigError(f"{key}: parsing Int failed, out of range")
    return v


def _maybe_text(obj: dict[str, Any], key: str) -> str | None:
    v = obj.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise TraceConfigError(f"{key}: parsing Text failed, expected String")
    return v


def _maybe_object(obj: dict[str, Any], key: str) -> None:
    """``obj .:? key`` at a record type: absent or null is Nothing, else it must be an object.

    The record's own fields are not checked (module docstring).
    """
    v = obj.get(key)
    if v is not None and not isinstance(v, dict):
        raise TraceConfigError(f"{key}: expected Object")


@dataclass(frozen=True, slots=True)
class _KeySet:
    """The top-level keys of one of the two configuration formats trace-dispatcher reads."""

    options: str
    metrics_prefix: str
    resource_frequency: str | None
    ints: tuple[str, ...]
    texts: tuple[str, ...]
    objects: tuple[str, ...]


_LEGACY_KEYS = _KeySet(
    options="TraceOptions",
    metrics_prefix="TraceOptionMetricsPrefix",
    resource_frequency="TraceOptionResourceFrequency",
    ints=("TraceOptionLedgerMetricsFrequency",),
    texts=("TraceOptionNodeName",),
    objects=("TraceOptionForwarder", "TracePrometheusSimpleRun"),
)
"""ConfigurationParser.hs:42-51 at 2.11.1, plus ``TracePrometheusSimpleRun``
(``tcPrometheusSimpleRun``, API.hs:180), as measured on 11.2.4."""

_NEW_KEYS = _KeySet(
    options="Options",
    metrics_prefix="MetricsPrefix",
    resource_frequency=None,
    ints=(),
    texts=(),
    objects=("Forwarder", "PrometheusSimpleRun"),
)
"""trace-dispatcher 2.13's newer keys (the ones its ``ToJSON`` renders,
cardano-testnet ``Testnet/Defaults.hs:368-377``), as measured on 11.2.4: no key
of this format sets the resource frequency."""


def _parse_keys(obj: dict[str, Any], keys: _KeySet) -> tuple[bool, TraceConfig]:
    """One format's ``ConfigRepresentation`` parse of a decoded object.

    The options key is required (``.:``) and must map namespaces to objects;
    every ``backends`` list is parsed. The other keys are optional (``.:?``)
    and refuse a value of the wrong type. Returns whether the options map is
    non-empty (``readConfigurationWithDefault``'s test, :112) and the config.
    """
    if keys.options not in obj:
        raise TraceConfigError(f'key "{keys.options}" not found')
    options = obj[keys.options]
    if not isinstance(options, dict):
        raise TraceConfigError(f"{keys.options}: expected Object")
    root: PrometheusSimple | None = None
    for ns, rep in options.items():
        if not isinstance(rep, dict):
            raise TraceConfigError(f"{keys.options}.{ns}: expected Object")
        backends = rep.get("backends")
        if backends is None:
            continue
        if not isinstance(backends, list):
            raise TraceConfigError(f"{keys.options}.{ns}.backends: expected Array")
        for b in backends:
            ps = _backend(b)
            # API.hs:189-195: the root namespace's first PrometheusSimple backend.
            if ns == "" and root is None and ps is not None:
                root = ps
    for key in keys.ints:
        _maybe_int(obj, key)
    for key in keys.texts:
        _maybe_text(obj, key)
    for key in keys.objects:
        _maybe_object(obj, key)
    frequency = None
    if keys.resource_frequency is not None:
        frequency = _maybe_int(obj, keys.resource_frequency)
    return bool(options), TraceConfig(
        prometheus_simple=root,
        metrics_prefix=_maybe_text(obj, keys.metrics_prefix),
        resource_frequency=frequency,
    )


def _parse_representation(obj: Any) -> tuple[bool, TraceConfig]:
    """``ConfigRepresentation``'s ``parseJSON`` as 11.2.4 runs it: the legacy keys, else the newer.

    The whole legacy-key parse is tried first; only when it fails is the
    newer-key parse tried, and its failure is the one reported (an Aeson
    ``<|>`` of the two record parses). So a file with both ``TraceOptions`` and
    ``Options`` uses ``TraceOptions`` and the other ``TraceOption*`` keys, unless
    one of those does not parse, and the keys of the two formats never mix
    (GOLDEN ``legacy-both-*``, ``*-options-legacy-*``,
    ``*-trace-options-new-prefix``).
    """
    if not isinstance(obj, dict):
        raise TraceConfigError("parsing ConfigRepresentation failed, expected Object")
    try:
        return _parse_keys(obj, _LEGACY_KEYS)
    except TraceConfigError:
        return _parse_keys(obj, _NEW_KEYS)


def trace_config_from_value(value: Any) -> TraceConfig:
    """The ``TraceConfig`` of a decoded configuration file, in either dialect.

    Legacy (no ``Configuration`` key): ``readConfigurationWithDefault`` with
    ``defaultCardanoConfig`` (ConfigurationParser.hs:104-120, API.hs:89-91):
    the file's options when it has any, else the default's (which have no
    ``PrometheusSimple``); the file's prefix, else ``cardano.node.metrics.``.

    Envelope: ``Cfg.tracingConfiguration`` of the ``HermodTracing`` object
    (CardanoConfigResolve.hs:208), as 11.2.4 resolves it: no defaults, and no
    ``HermodTracing`` means no tracing settings (module docstring).
    """
    if isinstance(value, dict) and "Configuration" in value:
        body = value["Configuration"]
        tracing = body.get("HermodTracing") if isinstance(body, dict) else None
        if tracing is None:
            return NO_TRACE_CONFIG
        if isinstance(tracing, str):
            raise TraceConfigError(
                "Configuration.HermodTracing as a file path is not supported by vibe-node"
            )
        _, tc = _parse_representation(tracing)
        return tc
    has_options, tc = _parse_representation(value)
    return TraceConfig(
        prometheus_simple=tc.prometheus_simple if has_options else None,
        metrics_prefix=DEFAULT_METRICS_PREFIX if tc.metrics_prefix is None else tc.metrics_prefix,
        resource_frequency=tc.resource_frequency,
    )


def read_trace_config(config_file: str | os.PathLike[str]) -> TraceConfig:
    """Read the configuration file's tracing settings (``initTraceDispatcher``, API.hs:86-91).

    The file is decoded as ``Yaml.decodeFileEither`` does (JSON or YAML).
    Raises :class:`TraceConfigError` where cardano-node 11.2.4 refuses it.
    """
    from vibe.cardano.node.cardano_config import load_configuration_file

    return trace_config_from_value(load_configuration_file(os.fspath(config_file)))
