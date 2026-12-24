#!/bin/sh
# Free the OpenBao HA stack with one command.
#
# A service behind a compose profile is removed only when `down` is given that
# profile, so the portal's dev OpenBao and the stack are both named.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
exec docker compose \
    -f "$here/../llng/docker-compose.yml" \
    -f "$here/docker-compose.yml" \
    --profile openbao down -v
