#!/usr/bin/env bash
# Forge watcher: tail vibe-node for ForgedBlock events, then check obelisk
# (preview-cardano-node-1) for whether that hash was accepted, rejected, or
# never observed. Runs forever; prints a single classification line per forge.

set -u

VIBE_CONTAINER="preview-sync-vibe-node-1"
OBELISK_HOST="obelisk"
OBELISK_CONTAINER="preview-cardano-node-1"
POLL_SECS=15
PROPAGATION_WAIT=60

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: started; polling ${VIBE_CONTAINER} every ${POLL_SECS}s"

# Track already-reported forges so we don't double-classify. Using a file
# for portability (script runs under /bin/sh-like invocation in some envs).
SEEN_FILE="$(mktemp -t forge_watcher_seen.XXXXXX)"
trap 'rm -f "${SEEN_FILE}"' EXIT

while true; do
  # Look back a bit further than poll interval to avoid edge misses.
  lookback=$((POLL_SECS * 4))
  logs=$(docker logs --since ${lookback}s "${VIBE_CONTAINER}" 2>&1 | grep "Forge.Loop.ForgedBlock" || true)
  if [[ -n "${logs}" ]]; then
    while IFS= read -r line; do
      # Extract slot, block_no, hash from the log line. Format observed:
      #   Forge.Loop.ForgedBlock slot=12345 block_no=678 hash=abc123...
      slot=$(echo "${line}" | grep -oE "slot=[0-9]+" | head -1 | cut -d= -f2)
      block_no=$(echo "${line}" | grep -oE "block_no=[0-9]+" | head -1 | cut -d= -f2)
      hash=$(echo "${line}" | grep -oE "hash=[0-9a-fA-F]+" | head -1 | cut -d= -f2)
      if [[ -z "${hash}" ]]; then
        # Fallback: try `block_hash=` or `id=`
        hash=$(echo "${line}" | grep -oE "(block_hash|id)=[0-9a-fA-F]+" | head -1 | cut -d= -f2)
      fi
      if [[ -z "${hash}" ]]; then
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: SKIP (no hash parsed) :: ${line}"
        continue
      fi
      key="${slot}-${hash}"
      if grep -qxF "${key}" "${SEEN_FILE}" 2>/dev/null; then
        continue
      fi
      echo "${key}" >> "${SEEN_FILE}"
      short_hash="${hash:0:16}"
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: FORGED slot=${slot} block_no=${block_no} hash=${short_hash}... waiting ${PROPAGATION_WAIT}s for obelisk propagation"
      sleep "${PROPAGATION_WAIT}"

      # Check obelisk for the hash. We grep the last ~10 minutes of obelisk
      # logs for the short hash (first 16 hex chars match the Haskell display).
      remote_cmd="docker logs --since 10m ${OBELISK_CONTAINER} 2>&1 | grep -iE '${short_hash}' || true"
      obelisk_lines=$(ssh "${OBELISK_HOST}" "${remote_cmd}" 2>/dev/null || true)

      if [[ -z "${obelisk_lines}" ]]; then
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: NO-RESPONSE slot=${slot} hash=${short_hash} -- obelisk never observed this hash"
      else
        # Check for HeaderError / InvalidHeader / rejection markers tied to
        # this hash. If we see a DownloadedHeader without a corresponding
        # HeaderError, count it as ACCEPTED.
        if echo "${obelisk_lines}" | grep -qiE "HeaderError|InvalidHeader|Reject|rejected"; then
          reason=$(echo "${obelisk_lines}" | grep -iE "HeaderError|InvalidHeader|Reject|rejected" | head -3)
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: REJECTED slot=${slot} hash=${short_hash} -- reasons:"
          echo "${reason}" | sed 's/^/    /'
        elif echo "${obelisk_lines}" | grep -qiE "DownloadedHeader|AddedToCurrentChain|AddBlock|switched"; then
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: ACCEPTED slot=${slot} hash=${short_hash} -- obelisk downloaded header"
        else
          # Saw the hash but couldn't classify cleanly.
          summary=$(echo "${obelisk_lines}" | head -2)
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: UNCLASSIFIED slot=${slot} hash=${short_hash} -- raw:"
          echo "${summary}" | sed 's/^/    /'
        fi
      fi
    done <<< "${logs}"
  fi
  sleep "${POLL_SECS}"
done
