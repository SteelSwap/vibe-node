#!/usr/bin/env bash
# build-vrf.sh — kept only because .github/workflows/tests.yml still calls it.
# The native extension is now `_sodium` (Praos VRF only); see build-sodium.sh.
# Delete this file once the workflow calls build-sodium.sh.
exec "$(dirname "${BASH_SOURCE[0]}")/build-sodium.sh" "$@"
