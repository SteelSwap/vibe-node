#!/bin/bash
# Usage: xfer.sh <volume>  -- stream a Mac docker volume to an identically named volume on pop-os
set -o pipefail
V="$1"
echo "START $V $(date -u +%FT%TZ) epoch=$(date +%s)"
if ssh -o BatchMode=yes pop-os "docker volume inspect $V" >/dev/null 2>&1; then echo "ABORT: $V already exists on pop-os"; exit 2; fi
docker run --rm --platform linux/arm64 -v "$V":/v:ro alpine:3.20 sh -c 'apk add -q zstd >/dev/null && tar -C /v -cf - . | zstd -T0 -3 -q' \
 | ssh -o BatchMode=yes pop-os "docker volume create $V >/dev/null && docker run --rm -i -v $V:/v alpine:3.20 sh -c 'apk add -q zstd >/dev/null && zstd -d -q | tar -C /v -xf -'"
RC=$?
echo "END $V $(date -u +%FT%TZ) epoch=$(date +%s) rc=$RC"
