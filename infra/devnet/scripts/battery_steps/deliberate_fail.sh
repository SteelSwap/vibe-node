#!/usr/bin/env bash
# deliberate_fail.sh: a step that always fails (summary fail, exit 1), so a
# battery can show that a failed step is recorded and the battery goes on.
. "$(dirname "$0")/lib.sh"
finish fail "deliberate failure: this step always fails"
