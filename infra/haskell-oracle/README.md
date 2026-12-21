# Haskell oracle toolbox (cardano-node 11.2.4)

The test oracle for vibe-node: the official **cardano-node 11.2.4** linux
release binaries (git rev `206291115de9cc2c6661827e60748468062f421b`) on a slim
Debian base. The Python client is `vibe.tools.oracle.toolbox`
(`DockerOracleToolbox`), which runs one binary per call with `docker run --rm`.
See [docs/reference/testing.md](../../docs/reference/testing.md#haskell-oracle-toolbox).

Haskell counterpart: the release's `releaseBins`
(`vendor/cardano-node/flake.nix:353-368`).

## Inputs (pinned)

| Input | Pin |
|-------|-----|
| `cardano-node-11.2.4-linux-amd64.tar.gz` | sha256 `fb69ec27ecf7ccaa9b44cdc0d4b3cc1e1a97898947b649a451faa9cd48ed5540` |
| `cardano-node-11.2.4-linux-arm64.tar.gz` | sha256 `f0bb8b864ec1e44f2b28effe051f17479672dfc50ad46e66d44cf0db6e51032b` |
| Base `debian:trixie-slim` | index digest `sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979` |

The tarballs are the assets of the GitHub release
<https://github.com/IntersectMBO/cardano-node/releases/tag/11.2.4>. Both sha256
values equal the release's `cardano-node-11.2.4-sha256sums.txt` and were
checked after download. `ADD --checksum` makes BuildKit refuse other bytes.
The binaries are statically linked.

## Build (reproducible)

```bash
# native architecture
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/haskell-oracle:11.2.4,rewrite-timestamp=true \
  infra/haskell-oracle

# x86-64 on another host (QEMU emulation runs only the build's version check)
docker buildx build --platform linux/amd64 --provenance=false \
  --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/haskell-oracle:11.2.4,rewrite-timestamp=true \
  infra/haskell-oracle
```

`SOURCE_DATE_EPOCH` is the release's publication time (2026-12-14T22:55:11Z).
With `rewrite-timestamp=true` and no provenance attestation, two clean builds
(`--no-cache`) gave the same image ID on each architecture.

With the default `docker` builder and the containerd image store (Docker 28.3,
BuildKit 0.23), the build ends with `ERROR: exporter option
"rewrite-timestamp" conflicts with "unpack"` and a non-zero exit **after** the
`naming to ... done` step. The image is complete and runnable at that point.
Do not rely on the exit status: compare
`docker image inspect --format '{{.Id}}' vibe-node/haskell-oracle:11.2.4`
with the pinned image IDs below.

## Pinned image IDs

| Arch | Image ID (containerd image store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------------|------------------------------------------|
| arm64 | `sha256:66690566d32fb64989f0a1747fa7db48222e9764daf6ff72b5bab7bd3a3c5496` | `sha256:c7e9f7a5fcf99c7cc4cd4be06e0117ca42ecfe84c5f435bb328b0754207fba15` |
| amd64 | `sha256:350947b77d214a89c21bba1a50e1ba28f228d334916a6aa6a8914a6818468f62` | `sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38` |

Built with Docker 28.3.2 (BuildKit 0.23.2). `vibe.tools.oracle.toolbox.PINNED_IMAGES`
holds the same values, and the `oracle` test `test_image_is_pinned` checks the
local image against them.

## Distribution

There is no registry push. Either rebuild (above) and compare the image ID, or
copy a saved image:

```bash
docker save vibe-node/haskell-oracle:11.2.4 -o haskell-oracle-11.2.4-$(uname -m).tar
docker load -i haskell-oracle-11.2.4-<arch>.tar
docker image inspect --format '{{.Id}}' vibe-node/haskell-oracle:11.2.4
```

## Check

```bash
docker run --rm vibe-node/haskell-oracle:11.2.4 cardano-node --version
# cardano-node 11.2.4 - linux-<arch> - ghc-9.6
# git rev 206291115de9cc2c6661827e60748468062f421b
uv run pytest tests/conformance/toolbox -m oracle
```

`cardano-cli --version` reports `cardano-cli 11.7.0.0` at the same git rev:
cardano-cli is versioned on its own, and 11.7.0.0 is the CLI shipped with node
11.2.4.
