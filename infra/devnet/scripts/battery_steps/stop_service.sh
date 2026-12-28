#!/usr/bin/env bash
# stop_service.sh SERVICE: destructive. Stops the service (docker compose
# stop, the container is kept); pass once it no longer runs.
. "$(dirname "$0")/lib.sh"
svc="${1:?usage: stop_service.sh SERVICE}"
docker compose stop "$svc"
running "$svc" && finish fail "$svc still runs after docker compose stop"
finish pass "$svc stopped"
