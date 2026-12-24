#!/bin/sh
# Start the OpenBao HA stack.
#
# The portal's file is named first on purpose: compose resolves every
# host path against the project directory, which is the directory of
# the first -f file.  The stack's mounts are written for that
# (../openbao-ha/...), which is also why the stack cannot simply be a
# profile of the portal's file.
set -eu

here=$(cd "$(dirname "$0")" && pwd)

compose() {
    docker compose \
        -f "$here/../llng/docker-compose.yml" \
        -f "$here/docker-compose.yml" "$@"
}

# The leaves are runtime artefacts and the nodes mount them: compose
# cannot mount what does not exist.
"$here/pki/issue.sh"

compose up -d

# The provisioner initializes the cluster once, unseals the nodes and
# writes the AppRole the portal reads: the stack is whole when it
# exits 0.
compose wait provisioner
