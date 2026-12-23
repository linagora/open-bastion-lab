#!/bin/sh
# Free the auditor's bench with one command.
#
# A service behind a compose profile is removed only when `down` is given that
# profile, so the portal's dev OpenBao and the bench are both named.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
exec docker compose \
    -f "$here/../llng/docker-compose.yml" \
    -f "$here/docker-compose.yml" \
    --profile openbao down -v
