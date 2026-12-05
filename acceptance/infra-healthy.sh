#!/bin/sh
# axx's readiness check for the infra service: exits 0 once all three
# containers in the acceptance stack pass their healthchecks.
healthy=$(docker compose -f acceptance/compose.yaml -p last-collage-axx ps --format '{{.Health}}' | grep -c '^healthy$')
test "$healthy" -eq 3
