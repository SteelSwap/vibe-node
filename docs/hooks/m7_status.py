"""M7 rework status tables, generated at docs build time.

An mkdocs hook (``hooks:`` in ``mkdocs.yml``). It joins two inputs:

* ``docs/status/registry.toml``: every module of the M7 rework plan, its
  session, kind and the review findings it is planned to close. Owned by the
  conformance devnet/harness session (module m7.0.0); module PRs never edit it.
* ``docs/status/m7.<sys>.<k>.toml``: one file per module, added by the PR
  that lands the module (usually a wave's integration PR). Because the file lands with the merge, its presence on
  ``main`` means the module is merged.

It replaces two markers in any page:

* ``<!-- m7:summary-table -->``: one row per system (modules merged, verified,
  findings closed).
* ``<!-- m7:modules-table -->``: one row per module.

Run ``python docs/hooks/m7_status.py --check`` to validate the status files
without building the site (CI does this).

Per-module file format (all keys except ``module`` and ``state`` optional)::

    module = "m7.0.0"          # must exist in registry.toml
    vnode = "VNODE-512"        # Plane work item
    pr = 151                   # GitHub PR number, or a list when a module
                               # lands in several PRs: pr = [184, 190]
    state = "merged"           # merged | verified (Haskell verification done)
    closes = ["EVID-17"]       # review finding IDs this module closed
    summary = "one line"
    [[evidence]]               # Haskell verification artifacts
    label = "golden corpus run"
    url = "https://..."
"""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

STATUS_DIR = Path(__file__).resolve().parent.parent / "status"
REPO_URL = "https://github.com/SteelSwap/vibe-node"
SUMMARY_MARKER = "<!-- m7:summary-table -->"
MODULES_MARKER = "<!-- m7:modules-table -->"
STATES = ("merged", "verified")
KINDS = ("repair", "defer-low", "conditional", "retired")
ALLOWED_KEYS = {"module", "vnode", "pr", "state", "closes", "summary", "evidence"}


class StatusError(ValueError):
    """A status or registry file is malformed."""


@dataclass(frozen=True)
class Module:
    """One plan module, from ``registry.toml``."""

    id: str
    slug: str
    session: str
    kind: str
    findings: tuple[str, ...]
    labels: tuple[str, ...]

    @property
    def system(self) -> str:
        """The ``m7.<sys>`` prefix."""
        return ".".join(self.id.split(".")[:2])

    @property
    def counted(self) -> bool:
        """Whether the module counts towards the repair totals."""
        return self.kind == "repair"


@dataclass(frozen=True)
class Status:
    """One module's status file."""

    module: str
    state: str
    vnode: str | None = None
    prs: tuple[int, ...] = ()
    closes: tuple[str, ...] = ()
    summary: str | None = None
    evidence: tuple[tuple[str, str], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Report:
    """Registry plus statuses."""

    systems: dict[str, str]
    modules: tuple[Module, ...]
    statuses: dict[str, Status]


def _sort_key(module_id: str) -> tuple:
    parts = module_id.split(".")[1:]
    key = []
    for p in parts:
        digits = "".join(c for c in p if c.isdigit())
        key.append((int(digits) if digits else 0, p))
    return tuple(key)


def load(status_dir: Path = STATUS_DIR) -> Report:
    """Load and validate the registry and every status file."""
    reg_path = status_dir / "registry.toml"
    try:
        reg = tomllib.loads(reg_path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise StatusError(f"{reg_path}: {e}") from e
    systems = {s["id"]: s["title"] for s in reg.get("system", [])}
    modules: list[Module] = []
    ids: set[str] = set()
    for m in reg.get("module", []):
        mod = Module(
            id=m["id"],
            slug=m["slug"],
            session=m["session"],
            kind=m["kind"],
            findings=tuple(m.get("findings", ())),
            labels=tuple(m.get("labels", ())),
        )
        if mod.kind not in KINDS:
            raise StatusError(f"registry: {mod.id} has unknown kind {mod.kind!r}")
        if mod.system not in systems:
            raise StatusError(f"registry: {mod.id} belongs to unknown system {mod.system}")
        if mod.id in ids:
            raise StatusError(f"registry: duplicate module {mod.id}")
        ids.add(mod.id)
        modules.append(mod)
    known_findings = {f for m in modules for f in m.findings}

    statuses: dict[str, Status] = {}
    for path in sorted(status_dir.glob("m7.*.toml")):
        try:
            data = tomllib.loads(path.read_text())
        except tomllib.TOMLDecodeError as e:
            raise StatusError(f"{path.name}: {e}") from e
        unknown = set(data) - ALLOWED_KEYS
        if unknown:
            raise StatusError(f"{path.name}: unknown keys {sorted(unknown)}")
        mid = data.get("module")
        if mid != path.stem:
            raise StatusError(f"{path.name}: module = {mid!r} must equal the file name")
        if mid not in ids:
            raise StatusError(f"{path.name}: {mid} is not in registry.toml")
        state = data.get("state")
        if state not in STATES:
            raise StatusError(f"{path.name}: state must be one of {STATES}, got {state!r}")
        closes = tuple(data.get("closes", ()))
        bad = [f for f in closes if f not in known_findings]
        if bad:
            raise StatusError(f"{path.name}: closes unknown finding IDs {bad}")
        pr = data.get("pr", [])
        prs = tuple(pr) if isinstance(pr, list) else (pr,)
        if not all(isinstance(n, int) and not isinstance(n, bool) for n in prs):
            raise StatusError(f"{path.name}: pr must be an integer or a list of integers")
        evidence = []
        for ev in data.get("evidence", []):
            if not {"label", "url"} <= set(ev):
                raise StatusError(f"{path.name}: every [[evidence]] needs label and url")
            evidence.append((ev["label"], ev["url"]))
        statuses[mid] = Status(
            module=mid,
            state=state,
            vnode=data.get("vnode"),
            prs=prs,
            closes=closes,
            summary=data.get("summary"),
            evidence=tuple(evidence),
        )
    modules.sort(key=lambda m: _sort_key(m.id))
    return Report(systems=systems, modules=tuple(modules), statuses=statuses)


def render_summary(report: Report) -> str:
    """One row per system."""
    rows = [
        "| System | Modules merged | Haskell-verified | Findings closed |",
        "|---|---|---|---|",
    ]
    tot = [0, 0, 0, 0, 0]
    for sys_id, title in sorted(report.systems.items(), key=lambda kv: _sort_key(kv[0])):
        mods = [m for m in report.modules if m.system == sys_id and m.counted]
        merged = [m for m in mods if m.id in report.statuses]
        verified = [m for m in merged if report.statuses[m.id].state == "verified"]
        planned = sum(len(m.findings) for m in mods)
        closed = sum(len(report.statuses[m.id].closes) for m in merged)
        rows.append(
            f"| {sys_id} {title} | {len(merged)} / {len(mods)} | {len(verified)} | "
            f"{closed} / {planned} |"
        )
        for i, v in enumerate((len(merged), len(mods), len(verified), closed, planned)):
            tot[i] += v
    rows.append(
        f"| **Total** | **{tot[0]} / {tot[1]}** | **{tot[2]}** | **{tot[3]} / {tot[4]}** |"
    )
    deferred = sum(1 for m in report.modules if m.kind == "defer-low")
    rows.append("")
    rows.append(
        f"Totals count repair modules only; {deferred} DEFER-LOW modules, conditional "
        "modules and retired modules are listed in the module table but not counted. "
        "A module is *merged* when its status file is on `main`, and *Haskell-verified* "
        "when its verification against cardano-node 11.2.4 is recorded."
    )
    return "\n".join(rows)


def _state_cell(module: Module, status: Status | None) -> str:
    if module.kind == "retired":
        return "retired"
    if status is None:
        return {"defer-low": "deferred", "conditional": "if needed"}.get(module.kind, "planned")
    return status.state


def render_modules(report: Report) -> str:
    """One row per module."""
    rows = [
        "| Module | Session | State | Plane | PR | Findings | Labels |",
        "|---|---|---|---|---|---|---|",
    ]
    for m in report.modules:
        st = report.statuses.get(m.id)
        name = f"`{m.id}-{m.slug}`"
        if m.kind == "retired":
            name = f"~~{name}~~"
        pr = ", ".join(f"[#{n}]({REPO_URL}/pull/{n})" for n in st.prs) if st else ""
        vnode = st.vnode if st and st.vnode else ""
        if st:
            findings = ", ".join(m.findings) if m.findings else ""
            if m.findings:
                findings = f"{len(st.closes)}/{len(m.findings)}: {findings}"
        else:
            findings = ", ".join(m.findings)
        rows.append(
            f"| {name} | {m.session} | {_state_cell(m, st)} | {vnode} | {pr} | "
            f"{findings} | {', '.join(m.labels)} |"
        )
    return "\n".join(rows)


def replace_markers(markdown: str, report: Report) -> str:
    """Substitute the status markers in a page.

    A marker must sit on a line of its own; the generated table keeps the
    marker's indentation, so it can live inside an admonition or tab.
    """
    renderers = {SUMMARY_MARKER: render_summary, MODULES_MARKER: render_modules}
    out = []
    for line in markdown.split("\n"):
        stripped = line.strip()
        if stripped in renderers:
            indent = line[: len(line) - len(line.lstrip())]
            out.extend(indent + t if t else t for t in renderers[stripped](report).split("\n"))
        else:
            out.append(line)
    return "\n".join(out)


def on_page_markdown(markdown, page, config, files):  # noqa: D103  (mkdocs hook signature)
    if SUMMARY_MARKER not in markdown and MODULES_MARKER not in markdown:
        return markdown
    return replace_markers(markdown, load())


def on_pre_build(config):  # noqa: D103  (mkdocs hook signature)
    load()  # fail the build early on a malformed status file


def main(argv: list[str]) -> int:
    """CLI: ``--check`` validates; ``--print`` renders both tables."""
    report = load()
    if "--print" in argv:
        print(render_summary(report))
        print()
        print(render_modules(report))
    else:
        print(f"ok: {len(report.modules)} modules, {len(report.statuses)} status files")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except StatusError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
