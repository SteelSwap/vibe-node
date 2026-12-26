#!/usr/bin/env bash
# Forge watcher: tail vibe-node for its forged blocks, then check the Haskell
# relay (over ssh, container HASKELL_CONTAINER on HASKELL_HOST) for whether that
# hash was accepted, rejected, or never observed. Runs forever; prints a single
# classification line per forge.
#
# vibe-node logs Haskell's TraceForgeEvent texts, labelled 'With label
# "Cardano", ' (vibe.cardano.forge.trace; ouroboros-consensus
# tracing/Ouroboros/Consensus/Tracing/Consensus.hs, forHuman). TraceForgedBlock
# ("Forged block in slot N") carries no hash, so a forge is read from the event
# that follows it: TraceAdoptedBlock ("Adopted block forged in slot N: <hash>",
# the block is on vibe-node's chain and can reach the relay) or
# TraceDidntAdoptBlock ("Didn't adopt forged block in slot N", reported as
# NOT-ADOPTED with no relay check: the block never left vibe-node).
#
# Usage: HASKELL_HOST=<ssh-host> [HASKELL_CONTAINER=<name>] forge_watcher.sh

set -u

VIBE_CONTAINER="preview-sync-vibe-node-1"
HASKELL_HOST="${HASKELL_HOST:?set HASKELL_HOST to the ssh host running the Haskell relay}"
HASKELL_CONTAINER="${HASKELL_CONTAINER:-preview-cardano-node-1}"
POLL_SECS=15
PROPAGATION_WAIT=60
# The forge's log lines (see the header).
FORGE_LINE_RE="With label \"Cardano\", (Adopted block forged in slot [0-9]+: [0-9a-f]+|Didn't adopt forged block in slot [0-9]+)"
ADOPTED_RE='With label "Cardano", Adopted block forged in slot ([0-9]+): ([0-9a-f]+)'
DIDNT_ADOPT_RE="With label \"Cardano\", Didn't adopt forged block in slot ([0-9]+)"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: started; polling ${VIBE_CONTAINER} every ${POLL_SECS}s"

# Print each line of stdin indented by four spaces.
indent() {
  local l
  while IFS= read -r l; do
    printf '    %s\n' "${l}"
  done
}

# Track already-reported forges so we don't double-classify. Using a file
# for portability (script runs under /bin/sh-like invocation in some envs).
SEEN_FILE="$(mktemp -t forge_watcher_seen.XXXXXX)"
trap 'rm -f "${SEEN_FILE}"' EXIT

while true; do
  # Look back a bit further than poll interval to avoid edge misses.
  lookback=$((POLL_SECS * 4))
  logs=$(docker logs --since ${lookback}s "${VIBE_CONTAINER}" 2>&1 | grep -E "${FORGE_LINE_RE}" || true)
  if [[ -n "${logs}" ]]; then
    while IFS= read -r line; do
      if [[ "${line}" =~ ${ADOPTED_RE} ]]; then
        slot="${BASH_REMATCH[1]}"
        hash="${BASH_REMATCH[2]}"
      elif [[ "${line}" =~ ${DIDNT_ADOPT_RE} ]]; then
        slot="${BASH_REMATCH[1]}"
        key="${slot}-not-adopted"
        if ! grep -qxF "${key}" "${SEEN_FILE}" 2>/dev/null; then
          echo "${key}" >> "${SEEN_FILE}"
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: NOT-ADOPTED slot=${slot} -- vibe-node forged it but did not adopt it"
        fi
        continue
      else
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: SKIP (no slot or hash parsed) :: ${line}"
        continue
      fi
      key="${slot}-${hash}"
      if grep -qxF "${key}" "${SEEN_FILE}" 2>/dev/null; then
        continue
      fi
      echo "${key}" >> "${SEEN_FILE}"
      short_hash="${hash:0:16}"
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: FORGED slot=${slot} hash=${short_hash}... waiting ${PROPAGATION_WAIT}s for relay propagation"
      sleep "${PROPAGATION_WAIT}"

      # Check the relay for the hash. We grep the last ~10 minutes of relay
      # logs for the short hash (first 16 hex chars match the Haskell display).
      remote_cmd="docker logs --since 10m ${HASKELL_CONTAINER} 2>&1 | grep -iE '${short_hash}' || true"
      # The command is built here on purpose: it expands on this side.
      # shellcheck disable=SC2029
      relay_lines=$(ssh "${HASKELL_HOST}" "${remote_cmd}" 2>/dev/null || true)

      if [[ -z "${relay_lines}" ]]; then
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: NO-RESPONSE slot=${slot} hash=${short_hash} -- relay never observed this hash"
      else
        # Check for HeaderError / InvalidHeader / rejection markers tied to
        # this hash. If we see a DownloadedHeader without a corresponding
        # HeaderError, count it as ACCEPTED.
        if echo "${relay_lines}" | grep -qiE "HeaderError|InvalidHeader|Reject|rejected"; then
          reason=$(echo "${relay_lines}" | grep -iE "HeaderError|InvalidHeader|Reject|rejected" | head -3)
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: REJECTED slot=${slot} hash=${short_hash} -- reasons:"
          indent <<< "${reason}"
        elif echo "${relay_lines}" | grep -qiE "DownloadedHeader|AddedToCurrentChain|AddBlock|switched"; then
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: ACCEPTED slot=${slot} hash=${short_hash} -- relay downloaded header"
        else
          # Saw the hash but couldn't classify cleanly.
          summary=$(echo "${relay_lines}" | head -2)
          echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] forge_watcher: UNCLASSIFIED slot=${slot} hash=${short_hash} -- raw:"
          indent <<< "${summary}"
        fi
      fi
    done <<< "${logs}"
  fi
  sleep "${POLL_SECS}"
done
