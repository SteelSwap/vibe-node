#!/bin/bash
# Usage: xfer.sh <volume> <ssh-host>
# Stream a local Docker volume to an identically named, NEW volume on <ssh-host>
# (tar | zstd over ssh). Aborts if the volume already exists there.
# --platform linux/arm64 matches an arm64 source; set it to the source
# architecture otherwise.
set -o pipefail
V="$1"; H="$2"
[ -n "$V" ] && [ -n "$H" ] || { echo "usage: $0 <volume> <ssh-host>" >&2; exit 2; }
echo "START $V $(date -u +%FT%TZ) epoch=$(date +%s)"
if ssh -o BatchMode=yes "$H" "docker volume inspect $V" >/dev/null 2>&1; then echo "ABORT: $V already exists on $H"; exit 2; fi
docker run --rm --platform linux/arm64 -v "$V":/v:ro alpine:3.20 sh -c 'apk add -q zstd >/dev/null && tar -C /v -cf - . | zstd -T0 -3 -q' \
 | ssh -o BatchMode=yes "$H" "docker volume create $V >/dev/null && docker run --rm -i -v $V:/v alpine:3.20 sh -c 'apk add -q zstd >/dev/null && zstd -d -q | tar -C /v -xf -'"
RC=$?
echo "END $V $(date -u +%FT%TZ) epoch=$(date +%s) rc=$RC"
exit $RC
