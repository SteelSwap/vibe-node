#!/usr/bin/env bash
# Compile and run masked_handler_order.hs in a GHC container; write the GHC
# reference vector next to it (m7.8.16c, VNODE-660):
#
#   packages/vibe-core/tests/fixtures/ghc/capture_masked_handler_order.sh <image>
#
# <image> is the GHC image to compile with, by digest
# (for example ghc@sha256:<digest>, or a locally built image's id). It is
# required: no image is assumed. Writes masked_handler_order.json (the
# program's output) and masked_handler_order.meta.json (the image's digest,
# the GHC version and the program's sha256), which
# packages/vibe-core/tests/test_inflight_exception.py compares vibe with.
set -euo pipefail

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  echo "usage: $0 <ghc-image>" >&2
  exit 2
fi
IMAGE="$1"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROGRAM="masked_handler_order.hs"
OUT="$HERE/masked_handler_order.json"
META="$HERE/masked_handler_order.meta.json"

[ -f "$HERE/$PROGRAM" ] || { echo "missing $HERE/$PROGRAM" >&2; exit 2; }

docker pull "$IMAGE" >/dev/null 2>&1 || true
DIGEST="$(docker image inspect --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{else}}{{.Id}}{{end}}' "$IMAGE")"
if command -v sha256sum >/dev/null 2>&1; then
  SHA="$(sha256sum "$HERE/$PROGRAM" | cut -d' ' -f1)"
else
  SHA="$(shasum -a 256 "$HERE/$PROGRAM" | cut -d' ' -f1)"
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

docker run --rm -v "$HERE:/src:ro" -v "$TMP:/out" "$IMAGE" bash -c '
  set -euo pipefail
  mkdir -p /tmp/build
  cp /src/masked_handler_order.hs /tmp/build/
  cd /tmp/build
  ghc --numeric-version > /out/ghc-version
  ghc -O0 -outputdir /tmp/build/obj -o /tmp/build/masked_handler_order masked_handler_order.hs > /out/build.log 2>&1 \
    || { cat /out/build.log >&2; exit 1; }
  ./masked_handler_order > /out/masked_handler_order.json'

cp "$TMP/masked_handler_order.json" "$OUT"
GHC_VERSION="$(tr -d '[:space:]' < "$TMP/ghc-version")"
cat > "$META" <<EOF
{
  "image": "$DIGEST",
  "ghc_version": "$GHC_VERSION",
  "program": "$PROGRAM",
  "program_sha256": "$SHA",
  "rts": "non-threaded, -O0"
}
EOF
echo "wrote $OUT and $META"
