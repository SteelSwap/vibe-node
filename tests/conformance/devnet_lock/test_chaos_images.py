"""The LazyFS chaos images in ``host-run.sh`` (m7.0.14, VNODE-482), checked without Docker.

The power-loss lane (``infra/devnet/scripts/killcycle.sh MODE=power-loss``)
builds two images from the tree through the chaos override
(``infra/devnet/chaos/docker-compose.chaos.yml``):
``vibe-devnet-chaos-vibe`` (FROM the vibe-node image, under the compose tag)
and ``vibe-devnet-chaos-haskell:11.2.4`` (FROM the pinned oracle image).
Checked, with the stubs of ``harness.py``:

* the override labels both builds with the shipped revision and their
  repository, and ``host-run.sh`` lists the same two images and the
  ``haskell-relay`` service;
* a long power-loss run tags both ``<repo>:<commit12>`` in its teardown, as
  it does the other three, and only those that carry the shipped commit;
  retention keeps the 5 newest per-commit tags and the build's own tag;
* every run's teardown names each chaos image on the host by its full ID and
  revision (none when there is none), under the tag its compose names, so a
  run's console records exactly which chaos images ran;
* the dangling count counts untagged chaos builds under their repository: the
  repository label wins over the compose service, which for the chaos vibe
  image (``vibe-relay``) would name the vibe-node repository.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from devnet_lock.harness import HOST_RUN, REPO, Host

pytestmark = pytest.mark.unit

REV = "0123456789abcdef0123456789abcdef01234567"
REV12 = REV[:12]
OTHER_REV = "fedcba9876543210fedcba9876543210fedcba98"
CHAOS_VIBE = "vibe-devnet-chaos-vibe"
CHAOS_HASKELL = "vibe-devnet-chaos-haskell"
REPO_LABEL = "dev.vibe-node.devnet.repository"
REVISION_LABEL = "org.opencontainers.image.revision"
OVERRIDE = REPO / "infra/devnet/chaos/docker-compose.chaos.yml"

BASE = 'docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile vibe-relay'
CHAOS = (
    "docker compose -f infra/devnet/docker-compose.yml"
    ' -f infra/devnet/chaos/docker-compose.chaos.yml -p "$PROJECT"'
    " --profile vibe-relay --profile chaos"
)
# killcycle.sh's builds (MODE=power-loss): the control's, then vibe's (the
# base file's vibe-relay first: the chaos vibe image is built FROM it).
POWER_LOSS_BUILDS = [
    "sh",
    "-c",
    f"{CHAOS} build devnet-init haskell-relay"
    f" && {BASE} build devnet-init vibe-relay"
    f" && {CHAOS} build devnet-init vibe-relay",
]


def ident(n: int) -> str:
    return f"sha256:{n:064x}"


def created(n: int) -> str:
    return f"2026-12-{n:02d}T10:00:00.5Z"


def tag_of(n: int) -> str:
    return f"{n:012x}"


def shell_values() -> dict[str, str]:
    """host-run.sh's top-level ``NAME="..."`` assignments, in order, each
    ``$OTHER`` expanded from the assignments before it (as bash does).
    """
    values: dict[str, str] = {}
    for m in re.finditer(
        r'^([A-Z_]+)="([^"$]*(?:\$[A-Z_]+[^"$]*)*)"$', HOST_RUN.read_text(), re.M
    ):
        values[m.group(1)] = re.sub(
            r"\$([A-Z_]+)", lambda v: values.get(v.group(1), ""), m.group(2)
        )
    return values


def shell_value(name: str) -> str:
    return shell_values()[name]


def test_the_override_labels_both_builds_and_host_run_lists_them():
    services = yaml.safe_load(OVERRIDE.read_text())["services"]
    images = {}
    for svc, repo, tag in (
        ("vibe-relay", CHAOS_VIBE, "${VIBE_DEVNET_IMAGE_TAG:-local}"),
        ("haskell-relay", CHAOS_HASKELL, "11.2.4"),
    ):
        s = services[svc]
        assert s["image"] == f"{repo}:{tag}", svc
        labels = s["build"]["labels"]
        assert labels[REVISION_LABEL] == "${VIBE_DEVNET_REVISION:-}", svc
        assert labels[REPO_LABEL] == repo, svc
        images[svc] = f"{repo}:{tag.replace('${VIBE_DEVNET_IMAGE_TAG:-local}', 'local')}"
    assert shell_value("CHAOS_IMAGES").split() == [images["vibe-relay"], images["haskell-relay"]]
    built = shell_value("BUILT_IMAGES").split()
    assert set(images.values()) <= set(built), built
    assert f"haskell-relay:{CHAOS_HASKELL}" in shell_value("BUILT_SERVICES").split()
    assert shell_value("REPO_LABEL") == REPO_LABEL


def test_a_power_loss_long_run_tags_and_records_both_chaos_images(host: Host):
    run = host.start("long", command=POWER_LOSS_BUILDS, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images, meta = host.images(), host.meta()
    calls = host.calls()
    for img in (f"{CHAOS_VIBE}:local", f"{CHAOS_HASKELL}:11.2.4"):
        repo = img.rpartition(":")[0]
        built = images[img]
        assert meta[built]["revision"] == REV
        assert images[f"{repo}:{REV12}"] == built
        assert ["tag", img, f"{repo}:{REV12}"] in calls
        assert f"tagged {repo}:{REV12} (revision {REV})" in out
        record = f"devnet-run: chaos image {img} = {built} revision {REV} (the shipped commit)"
        assert record in out.splitlines(), out
        # The record and the tags are the teardown's, under the long lock.
        assert out.index(record) < out.index(f"tagged {repo}") < out.index("released the lock")
    # The base vibe-node image, built first, is tagged as before.
    assert images[f"vibe-devnet-vibe-node:{REV12}"] == images["vibe-devnet-vibe-node:local"]


@pytest.mark.parametrize("revision", ["", OTHER_REV])
def test_chaos_images_of_another_commit_are_recorded_and_not_tagged(host: Host, revision: str):
    host.add_image(f"{CHAOS_VIBE}:local", ident(1), created(1), revision)
    host.add_image(f"{CHAOS_HASKELL}:11.2.4", ident(2), created(2), revision)
    run = host.start("long", command=["true"], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    assert not any(c[:1] == ["tag"] for c in host.calls())
    shown = revision or "unlabelled"
    for img, n in ((f"{CHAOS_VIBE}:local", 1), (f"{CHAOS_HASKELL}:11.2.4", 2)):
        assert (
            f"devnet-run: chaos image {img} = {ident(n)} revision {shown}"
            f" (not the shipped commit {REV12})" in out.splitlines()
        ), out


def test_a_run_without_chaos_images_prints_no_chaos_line(host: Host):
    run = host.start("long", command=["true"], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    assert "chaos image" not in out, out
    assert not any(c[:1] == ["tag"] for c in host.calls())


def test_without_a_revision_the_record_has_no_commit_note(host: Host):
    host.add_image(f"{CHAOS_HASKELL}:11.2.4", ident(3), created(3), REV)
    run = host.start("long", command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    assert f"devnet-run: chaos image {CHAOS_HASKELL}:11.2.4 = {ident(3)} revision {REV}" in (
        out.splitlines()
    ), out


@pytest.mark.parametrize("require", [False, True])
def test_a_short_run_records_the_chaos_vibe_image_under_its_compose_tag(host: Host, require: bool):
    """A short run never builds: it runs the chaos images already on the host,
    the vibe one under the tag compose names (``<commit12>`` with
    ``--require-image-commit``, else ``local``), which the record names.
    """
    tag = REV12 if require else "local"
    env = {"VIBE_DEVNET_REVISION": REV}
    if require:
        env["VIBE_DEVNET_REQUIRE_IMAGE_COMMIT"] = "1"
        for n, repo in enumerate(("vibe-devnet-vibe-node", "vibe-devnet-tests"), 10):
            host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    host.add_image(f"{CHAOS_VIBE}:{tag}", ident(4), created(4), REV)
    host.add_image(
        f"{CHAOS_VIBE}:{'local' if require else REV12}", ident(5), created(5), OTHER_REV
    )
    run = host.start("short", command=["true"], env=env)
    out = run.finish()
    assert run.rc == 0, out
    lines = [line for line in out.splitlines() if "chaos image" in line]
    assert lines == [
        f"devnet-run: chaos image {CHAOS_VIBE}:{tag} = {ident(4)} revision {REV} (the shipped commit)"
    ], out
    # The short slot never tags.
    assert not any(c[:1] == ["tag"] for c in host.calls())


def test_retention_covers_the_chaos_images(host: Host):
    """Six older per-commit tags of each chaos repository plus the new builds:
    the five newest stay, and so does each build's own tag.
    """
    for base, repo in ((0, CHAOS_VIBE), (10, CHAOS_HASKELL)):
        for n in range(1, 7):
            host.add_image(
                f"{repo}:{tag_of(n)}", ident(base + n), created(n), tag_of(n) + "0" * 28
            )
    run = host.start("long", command=POWER_LOSS_BUILDS, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images = host.images()
    for repo, own in ((CHAOS_VIBE, "local"), (CHAOS_HASKELL, "11.2.4")):
        kept = sorted(t.rpartition(":")[2] for t in images if t.startswith(f"{repo}:"))
        assert kept == sorted([REV12, own, *(tag_of(n) for n in (3, 4, 5, 6))]), kept
        assert ["image", "rm", f"{repo}:{tag_of(1)}"] in host.calls()
        assert ["image", "rm", f"{repo}:{tag_of(2)}"] in host.calls()
    flat = [a for c in host.calls() for a in c]
    assert "--force" not in flat and not any("prune" in a for a in flat)


def test_the_dangling_count_counts_chaos_builds_under_their_repository(host: Host):
    project, service = "com.docker.compose.project", "com.docker.compose.service"

    def add(n: int, labels: dict[str, str]) -> None:
        host.add_dangling("sha256:" + f"{n:02x}" * 32, labels)

    long_p = "vibe-devnet-a-0001"
    # The chaos vibe image: service vibe-relay, but the label names its repository.
    add(1, {project: long_p, service: "vibe-relay", REPO_LABEL: CHAOS_VIBE})
    add(2, {project: long_p, service: "vibe-relay", REPO_LABEL: CHAOS_VIBE})
    # The base file's vibe-relay build: no label, so the service decides.
    add(3, {project: long_p, service: "vibe-relay"})
    # The control image, labelled, and an older one built before the label.
    add(4, {project: long_p, service: "haskell-relay", REPO_LABEL: CHAOS_HASKELL})
    add(5, {project: long_p, service: "haskell-relay"})
    # A label naming no repository built from the tree: the service decides.
    add(6, {project: long_p, service: "vibe-node", REPO_LABEL: "something-else"})
    # Not counted: another project's chaos build, and a short-slot one.
    add(7, {project: "other-project", service: "vibe-relay", REPO_LABEL: CHAOS_VIBE})
    add(8, {project: "vibe-devshort-b-0002", service: "haskell-relay", REPO_LABEL: CHAOS_HASKELL})
    run = host.start("long", command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    line = (
        "devnet-run: 6 untagged vibe-devnet-* images on the host (not pruned):"
        " vibe-devnet-vibe-node 2, vibe-devnet-tests 0, vibe-devnet-init 0,"
        f" {CHAOS_VIBE} 2, {CHAOS_HASKELL} 2"
    )
    assert line in out.splitlines(), out
    for c in host.calls():
        assert "prune" not in c and c[:2] not in (["image", "rm"], ["rmi"]), c


def test_the_shipped_override_is_where_the_stub_looks():
    """The stub recognises the override by its file name; killcycle.sh names
    the same file.
    """
    text = (REPO / "infra/devnet/scripts/killcycle.sh").read_text()
    assert "-f infra/devnet/chaos/docker-compose.chaos.yml" in text
    assert Path(OVERRIDE).is_file()
