#!/usr/bin/env bash
# start_service.sh SERVICE: state-changing or destructive. Starts a service
# that is not running (docker compose up -d --no-deps; it refuses, void, a
# service that already runs: no step may `up` a running service); pass once it
# runs. After a wipe_volumes step the service starts on an empty volume.
. "$(dirname "$0")/lib.sh"
svc="${1:?usage: start_service.sh SERVICE}"
running "$svc" && finish void "$svc already runs; a step never restarts a running service"
docker compose up -d --no-deps "$svc"
running "$svc" || finish fail "$svc is not running after docker compose up"
finish pass "$svc started"
