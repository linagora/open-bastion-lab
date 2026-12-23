#!/bin/sh
# Rotate the static seal key, the way an operator retires one: the key that
# encrypted the data becomes previous_key, a new one becomes current_key, and
# the nodes restart one at a time to pick the new configuration up.
#
# Nothing is re-encrypted here, and nothing needs to be: previous_key is what
# lets a restarted node read what the old key wrote. Dropping it after every
# node has restarted is the second half of the rotation.
set -eu

seal=/seal
current=$(cat "$seal/current.id")
next="lab-$(( ${current#lab-} + 1 ))"

cp "$seal/current.key" "$seal/previous.key"
printf '%s\n' "$current" >"$seal/previous.id"
head -c 32 /dev/urandom >"$seal/current.key"
printf '%s\n' "$next" >"$seal/current.id"

OPENBAO_NODES=${OPENBAO_NODES:-openbao-1 openbao-2 openbao-3} \
    sh /bench/render-config.sh
echo "seal key rotated: $current is now previous_key, $next is current_key"
echo "restart the nodes one at a time to apply it"
